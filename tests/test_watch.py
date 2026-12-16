"""見守り（voice_ltl/watch.py）：見回す → 怪しければ確かめる → 連絡（モック）を 1 回。"""
import threading
import time

import pytest

from voice_ltl.notify import Alert, MockNotifier
from voice_ltl.still_images import StillCamera, placeholder_images
from voice_ltl.vision import Verdict, VisionError
from voice_ltl.watch import (BUSY, FOLLOW_LABEL, MSG_ACK_ON_FOLLOW_PAGE, MSG_FOLLOW_ALERTED, MSG_NO_FRAME,
                             MSG_PERSON_FIRST, MSG_TURN_FAILED, MSG_TURN_TIMEOUT, SHOTS_KEPT, TURN_DEGREES, Watch,
                             WatchConfig, watch_config, watch_loop)

TURN_S = 2.0   # FakeDriver の旋回にかかる秒数


class FakeDriver:
    """追尾のページの WatchMotion の代わり：status() を外から決められ、turn_left を記録する。"""

    def __init__(self, clock):
        self.clock = clock
        self._status = "idle"
        self.gen = 0
        self.stops = 0
        self.turns = []
        self.refuse = None    # RuntimeError の文：Go2 の様子で回れない
        self.started = None

    def status(self):
        return self._status

    def set_status(self, status):
        """外から決めた空き具合（追尾中など）。旋回ではないので、Rig.run は終わらせない。"""
        self._status = status
        self.started = None

    def generation(self):
        return self.gen

    def stop_count(self):
        return self.stops

    def stop(self):
        """止める操作：止めの回数と generation を進めて空きにする。"""
        self.stops += 1
        self.gen += 1
        self._status = "idle"

    def turn_left(self, degrees, expect_gen):
        if self._status in BUSY or expect_gen != self.gen:
            return None
        if self.refuse:
            raise RuntimeError(self.refuse)
        self.gen += 1
        self.turns.append(degrees)
        self._status = "busy"
        self.started = self.clock()
        return self.gen


class FrameCamera:
    """latest() が今の時刻の写真を返す。frozen を入れると、その時刻の古い写真しか返さない。"""

    def __init__(self, clock):
        self.clock = clock
        self.frozen = None

    def latest(self):
        t = self.clock() if self.frozen is None else self.frozen
        return t, "image/png", f"img@{t:.1f}".encode()


class ScriptedJudge:
    """見込みの列を順に返す（Exception なら raise）。尽きたら 0。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, image, content_type):
        self.calls.append((image, content_type))
        item = self.script.pop(0) if self.script else 0.0
        if isinstance(item, Exception):
            raise item
        return Verdict(item > 0, item, f"説明 {item}")


class Rig:
    def __init__(self, script=(), config=None, refuse=None):
        self.t = 0.0
        clock = lambda: self.t
        self.driver = FakeDriver(clock)
        self.camera = FrameCamera(clock)
        self.judge = ScriptedJudge(script)
        self.notifier = MockNotifier()
        self.watch = Watch(self.driver, self.camera, self.judge, self.notifier,
                           config or WatchConfig(), "偽物", refuse, wall=lambda: 1000.0 + self.t)

    def run(self, seconds, dt=0.1, finish_turns=True):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + dt, 6)
            d = self.driver
            if (finish_turns and d.status() == "busy" and d.started is not None
                    and self.t - d.started >= TURN_S - 1e-9):
                d.set_status("done")
            self.watch.step(self.t)

    def state(self):
        return self.watch.snapshot(self.t)["state"]

    def snap(self):
        return self.watch.snapshot(self.t)


def test_starts_off():
    rig = Rig()
    assert rig.state() == "off"
    rig.run(5)
    assert rig.judge.calls == [] and rig.driver.turns == []


def test_four_shots_three_turns_then_wait():
    rig = Rig([0.0] * 8)
    assert rig.watch.start(0.0) is None
    rig.run(20)
    assert len(rig.judge.calls) == 4
    assert rig.driver.turns == [TURN_DEGREES] * 3
    snap = rig.snap()
    assert snap["state"] == "waiting"
    assert [s["label"] for s in snap["shots"]] == ["1/4", "2/4", "3/4", "4/4"]
    assert 40.0 < snap["next_scan_in"] <= 60.0
    rig.run(60)                                   # 次の見回しは一周の終わりから 60 秒
    assert len(rig.judge.calls) == 8
    assert [s["label"] for s in rig.snap()["shots"]] == ["1/4", "2/4", "3/4", "4/4"]


def test_suspect_then_confirm_sends_one_alert():
    rig = Rig([0.0, 0.0, 0.5, 0.7])
    rig.watch.start(0.0)
    rig.run(10)
    assert rig.state() == "confirming"
    assert len(rig.driver.turns) == 2          # 3 枚目のあとは回らない
    assert len(rig.judge.calls) == 3
    rig.run(25)
    assert rig.state() == "confirming" and len(rig.judge.calls) == 3
    rig.run(10)
    assert rig.state() == "alerted"
    assert len(rig.notifier.sent) == 1
    alert = rig.notifier.sent[0]
    assert alert.likelihood == 0.7 and alert.description == "説明 0.7"
    snap = rig.snap()
    assert [a["likelihood"] for a in snap["alerts"]] == [0.7]
    assert snap["shots"][-1]["label"] == "確かめ"
    ctype, data = rig.watch.shot_image(snap["alerts"][0]["shot_id"])
    assert ctype == "image/png" and data == alert.image
    rig.run(200)
    assert len(rig.notifier.sent) == 1 and rig.state() == "alerted" and len(rig.judge.calls) == 4
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "waiting"
    assert rig.snap()["next_scan_in"] == pytest.approx(60.0)


@pytest.mark.parametrize("likelihood,confirming", [(0.39, False), (0.4, True)])
def test_suspect_threshold(likelihood, confirming):
    rig = Rig([likelihood, 0.0, 0.0, 0.0, 0.0])
    rig.watch.start(0.0)
    rig.run(0.2)
    assert (rig.state() == "confirming") is confirming


@pytest.mark.parametrize("likelihood,alerted", [(0.59, False), (0.6, True)])
def test_confirm_threshold(likelihood, alerted):
    rig = Rig([0.9, likelihood], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(2)
    assert rig.state() == ("alerted" if alerted else "waiting")
    assert len(rig.notifier.sent) == (1 if alerted else 0)


def test_does_not_turn_while_the_go2_is_busy():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.1)                                  # 1 枚目を撮って判断した
    assert len(rig.judge.calls) == 1 and rig.driver.turns == []
    rig.driver.set_status("busy")                 # 追尾が始まった
    rig.run(0.1)
    assert rig.driver.turns == []
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_PERSON_FIRST


def test_a_go2_that_cannot_turn_is_a_failure_with_the_reason():
    rig = Rig([0.0] * 4)
    rig.driver.refuse = "Go2 の状態が届いていません"
    rig.watch.start(0.0)
    rig.run(0.2)
    assert rig.driver.turns == []
    assert rig.state() == "waiting"
    assert rig.snap()["message"] == f"{MSG_TURN_FAILED}（Go2 の状態が届いていません）"


def test_waits_for_idle_before_scanning():
    rig = Rig([0.0] * 4)
    rig.driver.set_status("busy")
    rig.watch.start(0.0)
    rig.run(5, finish_turns=False)
    assert rig.judge.calls == [] and rig.state() == "waiting"
    rig.driver.set_status("done")
    rig.run(0.1)
    assert len(rig.judge.calls) == 1


def test_scan_now_skips_the_wait():
    rig = Rig([0.0] * 8)
    rig.watch.start(0.0)
    rig.run(20)
    assert len(rig.judge.calls) == 4
    rig.watch.scan_now(rig.t)
    rig.run(0.1)
    assert len(rig.judge.calls) == 5


def test_other_instruction_aborts_scan():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.3, finish_turns=False)
    assert len(rig.driver.turns) == 1
    rig.driver.gen += 1                           # 人の操作（「来て」など）が後から入った
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_PERSON_FIRST


def test_turn_error_is_a_failure():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.3, finish_turns=False)
    rig.driver.set_status("error")
    rig.run(0.1)
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_TURN_FAILED


def test_turn_timeout_is_a_failure():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.3, finish_turns=False)
    rig.run(59, finish_turns=False)
    assert rig.state() == "scanning"
    rig.run(2, finish_turns=False)
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_TURN_TIMEOUT


@pytest.mark.parametrize("frozen", [0.05, 2.5])   # 旋回の前の写真 / 旋回直後のぶれる間の写真
def test_stale_frame_is_never_judged(frozen):
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.2)                                  # 1 枚目を判断し、0.2 秒に旋回を頼む
    assert len(rig.judge.calls) == 1 and len(rig.driver.turns) == 1
    rig.camera.frozen = frozen
    rig.run(2.0)                                  # 2.2 秒に旋回が終わる → 2.7 秒より新しい写真だけ使う
    rig.run(3.4)                                  # 5.6 秒：まだ待つ
    assert len(rig.judge.calls) == 1 and rig.state() == "scanning"
    rig.run(0.3)                                  # 5.7 秒を過ぎた
    assert len(rig.judge.calls) == 1
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_NO_FRAME


def test_vision_error_is_shown_not_silent():
    rig = Rig([VisionError("AI の答えが読めませんでした")])
    rig.watch.start(0.0)
    rig.run(1)
    snap = rig.snap()
    assert snap["state"] == "waiting" and snap["message"] == "AI の答えが読めませんでした"
    assert snap["shots"][0]["error"] == "AI の答えが読めませんでした"
    assert rig.notifier.sent == [] and rig.driver.turns == []


def test_unexpected_judge_error_is_shown():
    rig = Rig([RuntimeError("boom")])
    rig.watch.start(0.0)
    rig.run(1)
    assert rig.state() == "waiting" and "RuntimeError" in rig.snap()["message"]


def _rig_in(state):
    if state == "waiting":
        rig = Rig([0.0] * 4)
        rig.driver.set_status("busy")
        rig.watch.start(0.0)
        rig.run(1, finish_turns=False)
    elif state == "scanning":
        rig = Rig([0.0] * 4)
        rig.watch.start(0.0)
        rig.run(0.3, finish_turns=False)
    elif state == "confirming":
        rig = Rig([0.9, 0.9])
        rig.watch.start(0.0)
        rig.run(0.2)
    else:
        rig = Rig([0.9, 0.9], WatchConfig(confirm_s=1.0))
        rig.watch.start(0.0)
        rig.run(2)
    assert rig.state() == state
    return rig


@pytest.mark.parametrize("state", ["waiting", "scanning", "confirming", "alerted"])
def test_stop_halts_from_every_state(state):
    rig = _rig_in(state)
    alerts = rig.snap()["alerts"]
    turns, sent = len(rig.driver.turns), len(rig.notifier.sent)
    rig.driver.stop()
    rig.run(0.1)
    assert rig.state() == "off"
    rig.run(200)
    assert len(rig.driver.turns) == turns and len(rig.notifier.sent) == sent
    assert rig.snap()["alerts"] == alerts


def test_stop_button_then_start_again():
    rig = Rig([0.0] * 8)
    rig.watch.start(0.0)
    rig.run(0.1)
    rig.driver.stop()
    rig.watch.stop()
    assert rig.state() == "off"
    rig.watch.start(rig.t)
    rig.run(0.1)
    assert rig.state() == "scanning"


def test_refuse_start_reason_is_returned():
    reason = "実機では偽の AI は使えません（env.txt の WATCH_VISION=openrouter）"
    rig = Rig(refuse=reason)
    assert rig.watch.start(0.0) == reason
    rig.run(5)
    assert rig.state() == "off" and rig.judge.calls == []


def test_snapshot_fields():
    rig = Rig()
    snap = rig.snap()
    assert set(snap) == {"state", "next_scan_in", "confirm_in", "scan", "message", "vision", "shots",
                         "alerts", "camera", "history_rev"}
    assert snap["vision"] == "偽物" and snap["camera"] is None and snap["next_scan_in"] is None
    assert snap["confirm_in"] is None and snap["scan"] is None and snap["history_rev"] == 0
    cam = StillCamera(placeholder_images(), "empty_room")
    w = Watch(rig.driver, cam, rig.judge, rig.notifier, WatchConfig(), "偽物")
    assert w.snapshot(0.0)["camera"] == {"names": ["fallen_person", "standing_person", "empty_room"],
                                         "current": "empty_room"}
    assert w.shot_image(12345) is None


def test_watch_config_from_env():
    assert watch_config({}) == WatchConfig()
    cfg = watch_config({"WATCH_INTERVAL_S": "120", "WATCH_CONFIRM_S": " 10 ",
                        "WATCH_SUSPECT": "0.3", "WATCH_MIN_CONFIDENCE": "0.8"})
    assert (cfg.interval_s, cfg.confirm_s, cfg.suspect, cfg.min_confidence) == (120.0, 10.0, 0.3, 0.8)
    for env in ({"WATCH_SUSPECT": "1.5"}, {"WATCH_MIN_CONFIDENCE": "-0.1"}, {"WATCH_INTERVAL_S": "0"},
                {"WATCH_CONFIRM_S": "abc"}, {"WATCH_INTERVAL_S": "nan"}, {"WATCH_INTERVAL_S": "inf"}):
        name = next(iter(env))
        with pytest.raises(ValueError, match=name):
            watch_config(env)


def test_watch_loop_stops_the_watch_after_an_error():
    calls = []

    class Broken:
        def step(self, now):
            calls.append("step")
            raise RuntimeError("boom")

        def stop(self):
            calls.append("stop")

    stop = threading.Event()
    t = threading.Thread(target=watch_loop, args=(Broken(), stop, 0.01))
    t.start()
    time.sleep(0.1)
    stop.set()
    t.join(2)
    assert not t.is_alive()
    assert calls[:2] == ["step", "stop"]


# ---------------- 止め・人の操作とぶつかるとき ----------------

def test_stop_while_the_ai_answers_a_confirm_sends_nothing():
    rig = Rig([0.9], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(0.2)
    assert rig.state() == "confirming"

    def judge(img, ct):
        rig.driver.stop()               # 「止まって」が AI の返事を待つ間に来た
        return Verdict(True, 0.9, "x")
    rig.watch.judge = judge
    rig.run(1.5)
    assert rig.notifier.sent == [] and rig.state() == "off"


def test_stop_while_the_ai_answers_a_scan_shot_turns_nothing():
    rig = Rig()

    def judge(img, ct):
        rig.driver.stop()
        return Verdict(False, 0.0, "x")
    rig.watch.judge = judge
    rig.watch.start(0.0)
    rig.run(1)
    assert rig.driver.turns == [] and rig.state() == "off"


def test_turn_is_refused_when_the_go2_moved_on():
    # 人の操作（generation が進む）が、旋回の頼みとぶつかっても受け付けない
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.1)                                  # 1 枚目のあと、次は旋回
    rig.driver.gen += 1
    rig.run(0.1)
    assert rig.driver.turns == []


def test_start_does_not_swallow_a_stop():
    rig = Rig([0.0] * 4)
    rig.driver.set_status("busy")
    rig.watch.start(0.0)
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "waiting"
    rig.driver.stop()
    rig.watch.start(rig.t)                        # 別のタブから「始める」
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "off"


def test_confirm_waits_while_busy_and_rescans_if_the_go2_moved():
    rig = Rig([0.9, 0.0, 0.0, 0.0, 0.0], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(0.2)
    assert rig.state() == "confirming"
    rig.driver.set_status("busy")                 # 追尾で Go2 が動いている
    rig.driver.gen += 1
    rig.run(2, finish_turns=False)
    assert rig.state() == "confirming" and len(rig.judge.calls) == 1
    rig.driver.set_status("done")
    rig.run(0.1)
    snap = rig.snap()
    assert snap["state"] == "waiting" and snap["next_scan_in"] == 0.0
    assert "やり直します" in snap["message"]
    rig.run(0.1)
    assert len(rig.judge.calls) == 2 and rig.notifier.sent == []


# ---------------- 記録（家族が見る履歴）とカメラ ----------------

def kinds(rig):
    return [e["kind"] for e in rig.watch.history()["events"]]


def test_history_records_a_quiet_round_with_its_four_photos():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(20)
    hist = rig.watch.history()
    assert [e["kind"] for e in hist["events"]] == ["start", "clear"]
    clear = hist["events"][-1]
    assert [s["label"] for s in clear["shots"]] == ["1/4", "2/4", "3/4", "4/4"]
    assert clear["message"] == "見回しました：倒れている人は見つかりませんでした"
    assert clear["at"] > hist["events"][0]["at"] >= 1000.0
    assert hist["rev"] == rig.snap()["history_rev"] == 2
    assert all(rig.watch.shot_image(s["id"]) is not None for s in clear["shots"])


def test_history_records_suspect_alert_and_ack():
    rig = Rig([0.0, 0.0, 0.5, 0.7], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(10)
    assert rig.state() == "alerted"
    rig.watch.acknowledge(rig.t)
    rig.watch.stop()
    events = rig.watch.history()["events"]
    assert [e["kind"] for e in events] == ["start", "suspect", "alert", "ack", "stop"]
    suspect, alert = events[1], events[2]
    assert suspect["shots"][0]["fallen_likelihood"] == 0.5 and "確かめます" in suspect["message"]
    assert alert["shots"][0]["label"] == "確かめ" and alert["shots"][0]["description"] == "説明 0.7"


def test_history_records_a_confirm_that_found_nobody_fallen():
    rig = Rig([0.5, 0.1], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(3)
    assert kinds(rig) == ["start", "suspect", "not_fallen"]


def test_history_records_errors_and_interruptions():
    rig = Rig([VisionError("AI に届きません")])
    rig.watch.start(0.0)
    rig.run(0.2)
    events = rig.watch.history()["events"]
    assert [e["kind"] for e in events] == ["start", "error"]
    assert events[-1]["message"] == "AI に届きません" and len(events[-1]["shots"]) == 1

    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.1)
    rig.driver.gen += 1                           # 人の操作が旋回より先に来た
    rig.run(0.1)
    assert kinds(rig) == ["start", "interrupted"]


def test_history_counts_a_stop_only_while_watching():
    rig = Rig()
    rig.watch.stop()                              # 止まっているときの「止める」は記録しない
    assert kinds(rig) == []
    rig.watch.start(0.0)
    rig.watch.start(0.0)                          # 2 度目の「始める」も記録しない
    rig.driver.stop()                             # 「止まって」
    rig.run(0.1)
    assert kinds(rig) == ["start", "stop"]


def test_history_photos_are_kept_up_to_a_limit_but_alert_photos_stay():
    rig = Rig([0.5, 0.9] + [0.0] * (SHOTS_KEPT + 8), WatchConfig(confirm_s=1.0, interval_s=1.0))
    rig.watch.start(0.0)
    rig.run(3)
    alert_id = rig.watch.history()["events"][-1]["shots"][0]["id"]
    rig.watch.acknowledge(rig.t)
    rig.run(400)
    ids = [s["id"] for e in rig.watch.history()["events"] for s in e["shots"]]
    assert len(ids) > SHOTS_KEPT + 4
    assert rig.watch.shot_image(ids[2]) is None                 # 古い写真は消える
    assert rig.watch.shot_image(alert_id) is not None           # 連絡の写真は残る
    assert rig.watch.shot_image(ids[-1]) is not None


def test_snapshot_shows_scan_progress_and_confirm_countdown():
    rig = Rig([0.0, 0.5], WatchConfig(confirm_s=30.0))
    rig.watch.start(0.0)
    rig.run(0.1)
    snap = rig.snap()
    assert snap["state"] == "scanning" and snap["scan"] == {"taken": 1, "total": 4}
    rig.run(3)
    snap = rig.snap()
    assert snap["state"] == "confirming" and snap["scan"] is None
    assert 26.0 < snap["confirm_in"] <= 30.0


def test_live_frame_comes_from_the_camera():
    rig = Rig()
    rig.t = 5.0
    assert rig.watch.live_frame() == (5.0, "image/png", b"img@5.0")

    class Broken:
        def latest(self):
            raise OSError("no camera")
    w = Watch(rig.driver, Broken(), rig.judge, rig.notifier, WatchConfig(), "偽物")
    assert w.live_frame() is None


# ---------------- 追従中の倒れを、見守りのお知らせとして受ける ----------------

class BrokenNotifier:
    def send(self, alert):
        raise RuntimeError("smtp down")


def follow_alert(t=1000.0):
    return Alert(t, "床に横になっている人", 0.8, b"img-follow", "image/jpeg")


def test_follow_fall_turns_the_watch_red_and_notifies_once():
    rig = Rig()
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    snap = rig.snap()
    assert snap["state"] == "alerted" and snap["message"] == MSG_FOLLOW_ALERTED
    a = snap["alerts"][-1]
    assert (a["source"], a["why"], a["heard"], a["likelihood"]) == ("follow", "no_reply", None, 0.8)
    assert rig.watch.shot_image(a["shot_id"]) == ("image/jpeg", b"img-follow")
    assert len(rig.notifier.sent) == 1
    ev = rig.watch.history()["events"][-1]
    assert ev["kind"] == "alert" and ev["source"] == "follow" and ev["shots"][0]["label"] == FOLLOW_LABEL


def test_follow_alert_ack_goes_back_to_off_when_the_watch_was_off():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "help", "助けて")
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "off" and calls == [1]
    assert [e["kind"] for e in rig.watch.history()["events"]] == ["alert", "ack"]


def test_follow_alert_ack_goes_back_to_waiting_when_watching():
    rig = Rig()
    rig.watch.start(0.0)
    rig.run(10)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "waiting" and rig.snap()["next_scan_in"] > 0


def test_a_stop_does_not_clear_a_follow_alert_and_ack_then_stays_off():
    rig = Rig()
    rig.watch.start(0.0)
    rig.run(10)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.driver.stop()
    rig.run(1)
    assert rig.state() == "alerted"
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "off"


def test_failed_notify_is_shown_on_a_follow_alert():
    rig = Rig()
    rig.watch.notifier = BrokenNotifier()
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    assert rig.state() == "alerted" and rig.snap()["message"].startswith("家族への連絡に失敗しました")


def test_follow_page_ack_clears_only_the_follow_alert():
    rig = Rig([0.0, 0.0, 0.5, 0.7], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(10)
    assert rig.state() == "alerted"              # 家の見回しのお知らせ
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge_follow(rig.t)
    assert rig.state() == "alerted"              # 家のお知らせは残る
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "waiting"


def test_follow_page_ack_alone_does_not_call_back():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge_follow(rig.t)
    assert rig.state() == "off" and calls == []
    assert rig.watch.history()["events"][-1]["message"] == MSG_ACK_ON_FOLLOW_PAGE


def test_stop_button_clears_a_follow_alert_without_calling_back():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.stop()
    assert rig.state() == "off" and calls == []
