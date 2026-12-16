"""追従中の倒れの確かめ（follow_fall）を見守り（watch）につなぐ（follow.link_fall_to_watch）。
連絡は見守りから 1 回だけ。どちらの画面で確認しても、両方が確認済みになる。"""
import threading

from tests.test_follow_fall import Rig as FallRig
from tests.test_watch import Rig as WatchRig
from voice_ltl.follow import follow_status, link_fall_to_watch
from voice_ltl.follow_fall import FallConfig
from voice_ltl.reply_judge import ReplyVerdict
from voice_ltl.watch import FOLLOW_LABEL


def linked(script=(0.9, 0.7), replies=(), config=None):
    fall, watch = FallRig(script=list(script), replies=list(replies), config=config), WatchRig()
    link_fall_to_watch(fall.check, watch.watch, clock=lambda: fall.t)
    return fall, watch


def kinds(watch):
    return [e["kind"] for e in watch.watch.history()["events"]]


def to_alert(fall):
    fall.stop_here()
    fall.run(3.2)
    fall.run(15.5)


def test_follow_fall_shows_on_the_watch_and_mails_once():
    fall, watch = linked()
    to_alert(fall)
    assert fall.state() == "alerted" and watch.state() == "alerted"
    assert fall.notifier.sent == [] and len(watch.notifier.sent) == 1


def test_family_ack_clears_both():
    fall, watch = linked()
    to_alert(fall)
    watch.watch.acknowledge(watch.t)
    assert watch.state() == "off" and fall.state() == "watching"


def test_follow_page_ack_clears_both():
    fall, watch = linked()
    to_alert(fall)
    fall.check.acknowledge(fall.t)
    assert fall.state() == "watching" and watch.state() == "off"
    assert kinds(watch) == ["follow_start", "suspect", "alert", "ack"]


def test_both_acks_at_once_do_not_lock_up():
    for _ in range(50):
        fall, watch = linked()
        to_alert(fall)
        a = threading.Thread(target=watch.watch.acknowledge, args=(watch.t,))
        b = threading.Thread(target=fall.check.acknowledge, args=(fall.t,))
        a.start()
        b.start()
        a.join(2)
        b.join(2)
        assert not a.is_alive() and not b.is_alive()
        assert watch.state() == "off" and fall.state() == "watching"


# ---------------- /watch は追尾の見守りの画面：確かめの様子も記録に出す ----------------

def test_following_and_each_check_go_to_the_watch_history():
    fall, watch = linked(script=(0.0, 0.9), config=FallConfig())
    fall.track.person.walking = True
    fall.check.step(0.0)
    fall.run(1.9)
    assert kinds(watch) == ["follow_start"]
    fall.run(0.1)                                   # 移動中の最初の撮影
    clear = watch.watch.history()["events"][-1]
    assert clear["kind"] == "clear" and clear["source"] == "follow"
    assert [s["label"] for s in clear["shots"]] == [FOLLOW_LABEL]
    assert clear["shots"][0]["at"] == 1002.0
    assert clear["shots"][0]["fallen_likelihood"] == 0.0
    assert watch.watch.shot_image(clear["shots"][0]["id"]) is not None    # 記録から写真を引ける
    fall.track.person.walking = False
    fall.run(2)                                    # 追尾を続けながら定期撮影し、声をかける
    suspect = watch.watch.history()["events"][-1]
    assert suspect["kind"] == "suspect" and suspect["shots"][0]["description"] == "説明 0.9"
    assert suspect["shots"][0]["at"] == 1004.0
    assert watch.state() == "off"                  # 声をかけている間は、まだお知らせにしない


def test_replies_walking_off_and_the_end_of_following_are_recorded():
    fall, watch = linked(script=(0.9,), replies=[ReplyVerdict("ok", "大丈夫と言っています", "test")])
    fall.stop_here()
    fall.run(3.2)
    fall.check.hear("大丈夫です")
    reply = watch.watch.history()["events"][-1]
    assert reply["kind"] == "reply" and reply["reply"] == "ok" and reply["heard"] == "大丈夫です"

    fall, watch = linked(script=(0.9,))
    fall.stop_here()
    fall.run(3.2)                                  # 声をかけて返事を待つ
    fall.track.person.walking = True               # 歩き出した
    fall.run(0.2)
    assert kinds(watch)[-1] == "walked"
    fall.track.owner = None                        # 追尾が終わった
    fall.run(0.2)
    assert kinds(watch) == ["follow_start", "suspect", "walked", "follow_end"]


def test_a_check_without_a_camera_picture_is_recorded_as_trouble():
    fall, watch = linked(script=())
    fall.camera.frozen = -100.0                    # 古い写真しか来ない
    fall.stop_here()
    fall.run(7)
    trouble = watch.watch.history()["events"][-1]
    assert trouble["kind"] == "error" and trouble["message"] == "カメラから写真が来ません"


def test_follow_status_for_the_watch_page():
    fall = FallRig(script=[0.9])
    status = follow_status(fall.track, fall.check)
    assert status["following"] and not status["walking"] and not status["waiting"]
    assert status["fall"]["settle_s"] == 3.0 and status["fall"]["recheck_s"] == 20.0
    assert status["fall"]["refused"] is None
    fall.stop_here()
    fall.run(3.2)
    status = follow_status(fall.track, fall.check)
    assert status["waiting"] and status["fall"]["state"] == "asking" and status["fall"]["reply_left"] > 10
    fall.track.person.walking = True
    assert follow_status(fall.track, fall.check)["walking"]
    fall.track.owner = None
    assert follow_status(fall.track, None) == {"following": False, "walking": False, "waiting": False,
                                               "fall": None}
