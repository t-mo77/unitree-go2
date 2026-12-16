"""追従の見守り（voice_ltl/follow_fall.py）の定期撮影・声かけ・返事・連絡。"""
import threading
from types import SimpleNamespace

import pytest

from tests.test_watch import FrameCamera, ScriptedJudge
from voice_ltl.follow_fall import (MSG_NO_FRAME, TEXTS, FallCheck, FallConfig, PageSpeaker, fall_config,
                                   fall_voices, make_fall_check)
from voice_ltl.notify import MockNotifier
from voice_ltl.reply_judge import FakeReplyJudge, ReplyVerdict
from voice_ltl.still_images import StillCamera, placeholder_images
from voice_ltl.vision import VisionError


class FakeTrack:
    def __init__(self):
        self.owner = threading.Event()        # 追従中
        self.waiting = False
        self.person = SimpleNamespace(walking=False)


class ScriptedReply:
    def __init__(self, *verdicts):
        self.verdicts = list(verdicts)
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        return self.verdicts.pop(0)


class RecordingSpeaker:
    def __init__(self, fail=False):
        self.said = []
        self.fail = fail

    def say(self, name):
        self.said.append(name)
        if self.fail:
            raise RuntimeError("speaker broken")


class Rig:
    def __init__(self, script=(), replies=(), config=None, speakers=None, refuse=None):
        self.t = 0.0
        self.track = FakeTrack()
        self.camera = FrameCamera(lambda: self.t)
        self.judge = ScriptedJudge(script)
        self.reply = ScriptedReply(*replies)
        self.speaker = RecordingSpeaker()
        self.notifier = MockNotifier()
        self.check = FallCheck(self.track, self.camera, self.judge, self.reply,
                               speakers if speakers is not None else [self.speaker], self.notifier,
                               config or FallConfig(settle_s=3.0, recheck_s=20.0), "偽物", refuse,
                               wall=lambda: 1000.0 + self.t, clock=lambda: self.t)

    def run(self, seconds, dt=0.1):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + dt, 6)
            self.check.step(self.t)

    def stop_here(self):
        """人が止まり、Go2 が人の方を向いて待つ。"""
        self.track.waiting = True

    def snap(self):
        return self.check.snapshot(self.t)

    def state(self):
        return self.snap()["state"]


def asking_rig(**kw):
    rig = Rig(script=[0.9, 0.9], **kw)
    rig.run(3.2)
    assert rig.state() == "asking"
    return rig


def test_takes_photos_every_two_seconds_while_walking():
    rig = Rig(script=[0.0, 0.0, 0.0], config=FallConfig())
    rig.track.person.walking = True
    rig.check.step(0.0)
    rig.run(1.9)
    assert rig.judge.calls == []
    rig.run(0.1)
    assert len(rig.judge.calls) == 1
    assert rig.snap()["shot"]["at"] == 1002.0
    rig.run(2.0)
    assert len(rig.judge.calls) == 2
    assert rig.snap()["shot"]["at"] == 1004.0
    rig.track.person.walking = False
    rig.stop_here()
    rig.run(2.0)
    assert len(rig.judge.calls) == 3
    assert rig.snap()["shot"]["at"] == 1006.0
    rig.track.owner = None
    rig.run(2.0)
    assert len(rig.judge.calls) == 3 and rig.state() == "off"


def test_suspect_asks_and_listens():
    rig = asking_rig()
    snap = rig.snap()
    assert rig.speaker.said == ["are_you_ok"]
    assert rig.check.listening() and snap["listening"] is True
    assert snap["reply_left"] == pytest.approx(15.0, abs=0.5)
    assert snap["shot"]["fallen_likelihood"] == 0.9


def test_below_suspect_does_not_ask():
    rig = Rig(script=[0.39])
    rig.stop_here()
    rig.run(4)
    assert rig.state() == "watching" and rig.speaker.said == []


def test_reply_ok_goes_back_to_watching_without_alert():
    rig = asking_rig(replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    verdict = rig.check.hear("大丈夫です")
    assert verdict.kind == "ok"
    assert rig.state() == "watching" and rig.notifier.sent == []
    assert "大丈夫です" in rig.snap()["message"]
    rig.run(10)
    assert len(rig.judge.calls) == 1          # 次の確かめは 20 秒後


def test_reply_help_alerts_at_once_and_says_notified():
    rig = asking_rig(replies=[ReplyVerdict("help", "足が痛いと言っている", "ai")])
    rig.check.hear("足が痛い")
    assert rig.state() == "alerted"
    assert len(rig.notifier.sent) == 1 and "「足が痛い」と言っています" in rig.notifier.sent[0].description
    assert rig.speaker.said == ["are_you_ok", "notified"]
    assert rig.snap()["heard"][0]["text"] == "足が痛い"


def test_urgent_words_alert_without_the_reply_ai():
    rig = asking_rig()
    rig.check.hear("助けて")
    assert rig.reply.calls == [] and rig.state() == "alerted"


def test_unclear_keeps_listening():
    rig = asking_rig(replies=[ReplyVerdict("unclear", "関係のない話", "ai")])
    rig.check.hear("今日は晴れ")
    assert rig.state() == "asking" and rig.snap()["heard"][0]["kind"] == "unclear"


def test_silence_then_still_fallen_alerts_once():
    rig = Rig(script=[0.9, 0.7])
    rig.stop_here()
    rig.run(3.2)
    rig.run(15.5)
    assert rig.state() == "alerted"
    assert len(rig.notifier.sent) == 1 and "返事がありません" in rig.notifier.sent[0].description
    rig.run(100)
    assert len(rig.notifier.sent) == 1 and len(rig.judge.calls) == 2


def test_silence_then_not_fallen_does_not_alert():
    rig = Rig(script=[0.9, 0.5])
    rig.stop_here()
    rig.run(19)
    assert rig.state() == "watching" and rig.notifier.sent == []


def test_person_walks_while_asking_cancels():
    rig = asking_rig()
    rig.track.person.walking = True
    rig.run(0.2)
    assert rig.state() == "watching" and rig.notifier.sent == []
    assert rig.check.hear("助けて") is None


def test_follow_end_during_ai_answer_says_and_sends_nothing():
    rig = Rig()

    def judge(image, kind):
        rig.track.owner = None                   # 停止ボタン（追従が終わった）
        return ScriptedJudge([0.9])(image, kind)
    rig.check.judge = judge
    rig.stop_here()
    rig.run(4)
    assert rig.state() == "off" and rig.speaker.said == [] and rig.notifier.sent == []


def test_follow_end_while_asking_says_nothing_more():
    rig = asking_rig()
    rig.track.owner = None
    rig.run(0.2)
    assert rig.state() == "off"
    assert rig.check.hear("助けて") is None
    rig.run(30)
    assert rig.speaker.said == ["are_you_ok"] and rig.notifier.sent == []


def test_no_new_check_while_asking_or_alerted():
    rig = Rig(script=[0.9, 0.9])
    rig.stop_here()
    rig.run(120)
    assert len(rig.judge.calls) == 2 and len(rig.notifier.sent) == 1


def test_failing_speaker_does_not_stop_the_others():
    broken, good = RecordingSpeaker(fail=True), RecordingSpeaker()
    rig = asking_rig(speakers=[broken, good])
    assert good.said == ["are_you_ok"]
    assert "声を出せませんでした" in rig.snap()["message"]


def test_speaker_last_error_is_shown():
    spk = RecordingSpeaker()
    spk.last_error = "Go2 のスピーカーが断りました（api 4001、code 3）"
    rig = asking_rig(speakers=[spk])
    assert "code 3" in rig.snap()["message"]


def test_camera_timeout_and_vision_error_are_shown():
    rig = Rig()
    rig.camera.frozen = -10.0                    # 古い写真しか来ない
    rig.stop_here()
    rig.run(6.5)
    assert rig.snap()["message"] == MSG_NO_FRAME and rig.state() == "watching"
    rig2 = Rig(script=[VisionError("AI の答えが読めませんでした")])
    rig2.stop_here()
    rig2.run(3.5)
    assert rig2.snap()["message"] == "AI の答えが読めませんでした" and rig2.notifier.sent == []


def test_refuse_keeps_it_off():
    rig = Rig(script=[0.9], refuse="Gazebo と実機では偽の AI は使えません")
    rig.stop_here()
    rig.run(10)
    assert rig.state() == "off" and rig.judge.calls == []
    assert rig.snap()["message"].startswith("Gazebo と実機では")


def test_acknowledge_after_alert():
    rig = asking_rig(replies=[])
    rig.check.hear("助けて")
    rig.check.acknowledge(rig.t)
    assert rig.state() == "watching"


def test_shot_image_and_snapshot_fields():
    rig = asking_rig()
    snap = rig.snap()
    assert set(snap) == {"state", "message", "vision", "listening", "reply_left", "shot", "heard",
                         "alerts", "alert_to", "say", "camera"}
    assert snap["alert_to"] == "mock"                   # 見守りにつないでいない
    assert rig.check.shot_image(snap["shot"]["id"])[0] == "image/png"
    assert rig.check.shot_image(9999) is None
    assert snap["say"] == [] and snap["camera"] is None


def test_page_speaker_recent_ids():
    page = PageSpeaker()
    for _ in range(12):
        page.say("are_you_ok")
    recent = page.recent()
    assert [r["id"] for r in recent] == list(range(3, 13))
    assert recent[-1]["text"] == TEXTS["are_you_ok"]


def test_fall_config_and_voice_setting():
    assert fall_config({}) == FallConfig()
    cfg = fall_config({"FALL_SETTLE_S": "5", "FALL_REPLY_S": "20", "FALL_SUSPECT": "0.3"})
    assert (cfg.settle_s, cfg.reply_s, cfg.suspect) == (5.0, 20.0, 0.3)
    for env in ({"FALL_SUSPECT": "1.5"}, {"FALL_MIN_CONFIDENCE": "-1"}, {"FALL_RECHECK_S": "0"}):
        with pytest.raises(ValueError, match=next(iter(env))):
            fall_config(env)
    assert fall_voices({}, "robot") == ["go2", "page"]
    assert fall_voices({}, "fake") == ["page"]
    assert fall_voices({"FALL_VOICE": " page , go2 "}, "fake") == ["page", "go2"]
    with pytest.raises(ValueError, match="FALL_VOICE"):
        fall_voices({"FALL_VOICE": "radio"}, "fake")


def test_make_fall_check():
    track = FakeTrack()
    cam = StillCamera(placeholder_images(), "fallen_person")
    assert make_fall_check({"FALL_CHECK": "0"}, "fake", track, cam) is None
    check = make_fall_check({}, "fake", track, cam)
    assert check is not None and check.refuse is None
    assert check.snapshot(0.0)["camera"]["current"] == "fallen_person"
    robot = make_fall_check({}, "robot", track, FrameCamera(lambda: 0.0),
                            go2_speaker_factory=lambda: RecordingSpeaker())
    assert robot.refuse and "偽の AI" in robot.refuse

    def broken():
        raise RuntimeError("no rclpy")
    check = make_fall_check({"FALL_VOICE": "go2"}, "fake", track, cam, go2_speaker_factory=broken)
    assert "Go2 のスピーカーが使えません" in check.snapshot(0.0)["message"]
    assert any(isinstance(s, PageSpeaker) for s in check.speakers)


def test_fake_reply_judge_end_to_end_with_still_camera():
    track = FakeTrack()
    cam = StillCamera(placeholder_images(), "fallen_person")
    check = make_fall_check({"FALL_SETTLE_S": "1"}, "fake", track, cam)
    t = 0.0
    track.waiting = True
    for _ in range(20):
        t += 0.1
        check.step(t)
    assert check.listening()
    assert check.snapshot(t)["say"][-1]["text"] == TEXTS["are_you_ok"]
    assert check.hear("大丈夫です").kind == "ok"
    assert isinstance(check.reply_judge, FakeReplyJudge)


@pytest.mark.parametrize("text", ["大丈夫ですか？聞こえたら、返事をしてください。", "聞こえたら返事をしてください",
                                  "大丈夫ですか", "ご家族に連絡しました"])
def test_own_voice_is_not_a_reply(text):
    # Go2 やページが話した声を、追従のページのマイクが拾っても、返事として扱わない
    rig = asking_rig(replies=[ReplyVerdict("ok", "x", "ai")])
    verdict = rig.check.hear(text)
    assert verdict.by == "echo" and verdict.kind == "unclear"
    assert rig.reply.calls == [] and rig.state() == "asking" and rig.snap()["heard"] == []


@pytest.mark.parametrize("text", ["大丈夫", "大丈夫です", "はい、大丈夫です"])
def test_real_ok_replies_are_not_taken_for_own_voice(text):
    rig = asking_rig(replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    assert rig.check.hear(text).kind == "ok" and rig.state() == "watching"


# ---------------- 最終確認で見つかった穴 ----------------

class SlowJudge:
    """答えるあいだに時計を進める AI（画像）。"""

    def __init__(self, rig, script, seconds):
        self.rig, self.inner, self.seconds = rig, ScriptedJudge(script), seconds

    def __call__(self, image, kind):
        self.rig.t += self.seconds
        return self.inner(image, kind)


def test_photo_interval_does_not_include_ai_processing_time():
    rig = Rig(config=FallConfig())
    rig.check.judge = SlowJudge(rig, [0.0, 0.0], 1.0)
    rig.check.step(0.0)
    rig.run(2.0)
    assert rig.t == 3.0
    assert rig.snap()["shot"]["at"] == 1002.0
    rig.run(1.0)
    assert len(rig.check.judge.inner.calls) == 2
    assert rig.t == 5.0 and rig.snap()["shot"]["at"] == 1004.0


def test_reply_window_counts_from_after_the_ai_and_the_question():
    rig = Rig(script=[0.9, 0.9])
    rig.check.judge = SlowJudge(rig, [0.9, 0.9], 10.0)     # 画像の AI に 10 秒かかる
    rig.stop_here()
    rig.run(3.2)
    assert rig.state() == "asking"
    assert rig.snap()["reply_left"] >= 15.0                # AI の 10 秒で削られない
    rig.run(14)
    assert rig.state() == "asking"


def test_reply_window_waits_for_the_question_to_be_spoken():
    spk = RecordingSpeaker()
    spk.estimate = lambda name: 6.0                        # 言い終えるまで 6 秒
    rig = asking_rig(speakers=[spk])
    assert rig.snap()["reply_left"] == pytest.approx(21.0, abs=0.5)


def test_help_during_the_photo_after_silence_still_alerts():
    rig = Rig(script=[0.9, 0.3], replies=[])
    rig.stop_here()
    rig.run(3.2)
    rig.run(15.2)                                          # 時間切れ → 撮り直し中
    assert rig.check.listening()
    rig.check.hear("助けて")
    assert rig.state() == "alerted" and len(rig.notifier.sent) == 1


def test_help_shortly_after_a_silent_not_fallen_check_still_alerts():
    rig = Rig(script=[0.9, 0.3])
    rig.stop_here()
    rig.run(19)
    assert rig.state() == "watching"                       # 返事なし・倒れていない
    assert rig.check.listening()                           # 少しの間は遅れた返事を受ける
    rig.check.hear("助けて")
    assert rig.state() == "alerted"
    rig2 = Rig(script=[0.9, 0.3])
    rig2.stop_here()
    rig2.run(19 + 10)
    assert not rig2.check.listening()


def test_slow_reply_ai_answer_still_counts_after_the_window_moves_on():
    rig = Rig(script=[0.9, 0.3])
    rig.stop_here()
    rig.run(3.2)

    def slow_reply(text):
        rig.run(16)                                        # 判断の間に時間切れ・撮り直しへ
        return ReplyVerdict("help", "足が痛い", "ai")
    rig.check.reply_judge = slow_reply
    rig.check.hear("足が痛いです")
    assert rig.state() == "alerted"


def test_echo_and_reply_in_one_segment():
    rig = asking_rig(replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    rig.check.hear("大丈夫ですか？聞こえたら、返事をしてください。大丈夫です")
    assert rig.reply.calls == ["大丈夫です"] and rig.state() == "watching"
    rig2 = asking_rig()
    rig2.check.hear("大丈夫ですか？聞こえたら、返事をしてください。助けて")
    assert rig2.state() == "alerted"


def test_person_walks_during_the_ai_answer():
    rig = Rig()

    def judge(image, kind):
        rig.track.person.walking = True                    # 答えを待つ間に立ち上がって歩き出した
        return ScriptedJudge([0.9])(image, kind)
    rig.check.judge = judge
    rig.stop_here()
    rig.run(3.5)
    assert rig.state() == "watching" and rig.speaker.said == []
    assert rig.snap()["shot"]["fallen_likelihood"] == 0.9


def test_stop_cancels_the_speakers():
    spk = RecordingSpeaker()
    spk.cancelled = 0
    spk.cancel = lambda: setattr(spk, "cancelled", spk.cancelled + 1)
    rig = asking_rig(speakers=[spk])
    rig.track.owner = None
    rig.run(0.2)
    assert spk.cancelled >= 1


def test_do_not_ask_again_and_again_while_resting():
    rig = Rig(script=[0.9] + [0.5] * 20, replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    rig.stop_here()
    rig.run(3.2)
    rig.check.hear("大丈夫です")
    rig.run(120)                                           # 休んでいる。見込み 0.5 が続く
    assert rig.speaker.said == ["are_you_ok"]


def test_ask_again_when_clearly_fallen_after_a_while():
    rig = Rig(script=[0.9] + [0.9] * 20, replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    rig.stop_here()
    rig.run(3.2)
    rig.check.hear("大丈夫です")
    rig.run(50)
    assert rig.speaker.said == ["are_you_ok"]              # すぐには聞き直さない
    rig.run(40)
    assert rig.speaker.said.count("are_you_ok") == 2        # しばらくして、はっきり倒れていそうなら聞き直す


def test_confirm_photo_failure_after_silence_alerts():
    rig = Rig(script=[0.9, VisionError("AI の答えが読めませんでした")])
    rig.stop_here()
    rig.run(19)
    assert rig.state() == "alerted"
    assert "写真では確かめられませんでした" in rig.notifier.sent[0].description


def test_page_speaker_items_carry_the_instance():
    a, b = PageSpeaker(), PageSpeaker()
    a.say("are_you_ok")
    b.say("are_you_ok")
    assert a.recent()[0]["instance"] != b.recent()[0]["instance"]


def test_message_says_why_no_question_after_an_ok():
    rig = Rig(script=[0.9, 0.9], replies=[ReplyVerdict("ok", "大丈夫と言っている", "ai")])
    rig.stop_here()
    rig.run(3.2)
    rig.check.hear("大丈夫です")
    rig.run(21)                                            # 聞き直しを控えている間の撮り直し（見込み 0.9）
    message = rig.snap()["message"]
    assert "倒れている様子はありません" not in message and "大丈夫" in message


# ---------------- 見守りにつないだとき（連絡を渡す・確認を伝え合う） ----------------

def relay_into(rig):
    rig.relayed = []
    rig.check.relay = lambda alert, why, heard: rig.relayed.append((alert, why, heard))
    return rig


def test_silence_alert_goes_to_the_watch_not_the_mail():
    rig = relay_into(Rig(script=[0.9, 0.7]))
    rig.stop_here()
    rig.run(3.2)
    rig.run(15.5)
    assert rig.state() == "alerted" and rig.notifier.sent == []
    (alert, why, heard), = rig.relayed
    assert (why, heard) == ("no_reply", None) and "返事" not in alert.description
    assert rig.snap()["message"].startswith("見守りの画面に知らせました：返事がありません")
    assert rig.snap()["alert_to"] == "watch" and "notified" in rig.speaker.said


def test_help_reply_is_relayed_with_what_was_heard():
    rig = relay_into(asking_rig(replies=[]))
    rig.check.hear("助けて")
    assert [(w, h) for _, w, h in rig.relayed] == [("help", "助けて")]


def test_a_broken_relay_falls_back_to_the_mail():
    rig = Rig(script=[0.9, 0.7])

    def broken(*args):
        raise RuntimeError("watch down")

    rig.check.relay = broken
    rig.stop_here()
    rig.run(3.2)
    rig.run(15.5)
    assert rig.state() == "alerted" and len(rig.notifier.sent) == 1
    assert "返事がありません" in rig.notifier.sent[0].description


def test_acknowledge_tells_the_other_side_once():
    rig = asking_rig(replies=[])
    calls = []
    rig.check.on_ack = lambda: calls.append(1)
    rig.check.hear("助けて")
    rig.check.acknowledge(rig.t)
    rig.check.acknowledge(rig.t)                 # alerted でないので 2 回目は何もしない
    assert rig.state() == "watching" and calls == [1]


def test_acknowledge_from_the_watch_does_not_call_back():
    rig = asking_rig(replies=[])
    calls = []
    rig.check.on_ack = lambda: calls.append(1)
    rig.check.hear("助けて")
    rig.check.acknowledge(rig.t, relay=False)
    assert rig.state() == "watching" and calls == []


def test_without_relay_nothing_changes():
    rig = Rig(script=[0.9, 0.7])
    rig.stop_here()
    rig.run(3.2)
    rig.run(15.5)
    assert len(rig.notifier.sent) == 1 and rig.snap()["alert_to"] == "mock"
