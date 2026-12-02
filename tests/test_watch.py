"""見守り（voice_ltl/watch.py）：見回す → 怪しければ確かめる → 連絡（モック）を 1 回。"""
import math
import threading
import time

import pytest

from sim.sim_core import SimGo2
from voice_ltl.camera import StillCamera, placeholder_images
from voice_ltl.llm import FakeLLM
from voice_ltl.notify import MockNotifier
from voice_ltl.session import BUSY, DirectSimLink, Session
from voice_ltl.vision import FakeVision, Verdict, VisionError
from voice_ltl.watch import TURN_FORMULA, TURN_LABEL, Watch, WatchConfig, watch_config, watch_loop

MSG_VOICE_FIRST = "声の指示を優先しました"


class FakeDriver:
    """Session の代わり：status() を外から決められ、submit_formula を記録する。"""

    def __init__(self, clock):
        self.clock = clock
        self._status = "idle"
        self.gen = 0
        self.formulas = []
        self.started = None
        self.listeners = []

    def status(self):
        return self._status

    def set_status(self, status):
        self._status = status

    def generation(self):
        return self.gen

    def submit_formula(self, formula, label, expect_gen=None):
        if self._status in BUSY or (expect_gen is not None and expect_gen != self.gen):
            return None
        self.gen += 1
        self.formulas.append((formula, label))
        self._status = "executing"
        self.started = self.clock()
        return self.gen

    def finish(self, status="done"):
        self._status = status

    def add_stop_listener(self, fn):
        self.listeners.append(fn)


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
    def __init__(self, script=(), config=None, refuse=None, turn_s=2.0):
        self.t = 0.0
        clock = lambda: self.t
        self.driver = FakeDriver(clock)
        self.camera = FrameCamera(clock)
        self.judge = ScriptedJudge(script)
        self.notifier = MockNotifier()
        self.turn_s = turn_s
        self.watch = Watch(self.driver, self.camera, self.judge, self.notifier,
                           config or WatchConfig(), "偽物", refuse, wall=lambda: 1000.0 + self.t)

    def run(self, seconds, dt=0.1, finish_turns=True):
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = round(self.t + dt, 6)
            d = self.driver
            if finish_turns and d.status() == "executing" and self.t - d.started >= self.turn_s - 1e-9:
                d.finish("done")
            self.watch.step(self.t)

    def state(self):
        return self.watch.snapshot(self.t)["state"]

    def snap(self):
        return self.watch.snapshot(self.t)


def test_starts_off():
    rig = Rig()
    assert rig.state() == "off"
    rig.run(5)
    assert rig.judge.calls == [] and rig.driver.formulas == []


def test_four_shots_three_turns_then_wait():
    rig = Rig([0.0] * 8)
    assert rig.watch.start(0.0) is None
    rig.run(20)
    assert len(rig.judge.calls) == 4
    assert rig.driver.formulas == [(TURN_FORMULA, TURN_LABEL)] * 3
    snap = rig.snap()
    assert snap["state"] == "waiting"
    assert [s["label"] for s in snap["shots"]] == ["1/4", "2/4", "3/4", "4/4"]
    assert 40.0 < snap["next_scan_in"] <= 60.0
    rig.run(60)                                   # 次の見回しは一周の終わりから 60 秒
    assert len(rig.judge.calls) == 8
    assert [s["label"] for s in rig.snap()["shots"]] == ["1/4", "2/4", "3/4", "4/4"]


def test_turn_formula_is_one_left_turn():
    assert TURN_FORMULA == "F turned_left" and TURN_LABEL == "（見守り）左に回る"


def test_suspect_then_confirm_sends_one_alert():
    rig = Rig([0.0, 0.0, 0.5, 0.7])
    rig.watch.start(0.0)
    rig.run(10)
    assert rig.state() == "confirming"
    assert len(rig.driver.formulas) == 2          # 3 枚目のあとは回らない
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


def test_does_not_turn_while_transcribing():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.1)                                  # 1 枚目を撮って判断した
    assert len(rig.judge.calls) == 1 and rig.driver.formulas == []
    rig.driver.set_status("transcribing")
    rig.run(0.1)
    assert rig.driver.formulas == []
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_VOICE_FIRST


def test_waits_for_idle_before_scanning():
    rig = Rig([0.0] * 4)
    rig.driver.set_status("executing")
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
    assert len(rig.driver.formulas) == 1
    rig.driver.gen += 1                           # 声の指示が後から入った
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "waiting" and rig.snap()["message"] == MSG_VOICE_FIRST


def test_turn_error_is_a_failure():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.3, finish_turns=False)
    rig.driver.finish("error")
    rig.run(0.1)
    assert rig.state() == "waiting" and rig.snap()["message"] == "旋回できませんでした"


def test_turn_timeout_is_a_failure():
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.3, finish_turns=False)
    rig.run(59, finish_turns=False)
    assert rig.state() == "scanning"
    rig.run(2, finish_turns=False)
    assert rig.state() == "waiting" and rig.snap()["message"] == "旋回が終わりません"


@pytest.mark.parametrize("frozen", [0.05, 2.5])   # 旋回の前の写真 / 旋回直後のぶれる間の写真
def test_stale_frame_is_never_judged(frozen):
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.2)                                  # 1 枚目を判断し、0.2 秒に旋回を頼む
    assert len(rig.judge.calls) == 1 and len(rig.driver.formulas) == 1
    rig.camera.frozen = frozen
    rig.run(2.0)                                  # 2.2 秒に旋回が終わる → 2.7 秒より新しい写真だけ使う
    rig.run(3.4)                                  # 5.6 秒：まだ待つ
    assert len(rig.judge.calls) == 1 and rig.state() == "scanning"
    rig.run(0.3)                                  # 5.7 秒を過ぎた
    assert len(rig.judge.calls) == 1
    assert rig.state() == "waiting" and rig.snap()["message"] == "カメラから写真が来ません"


def test_vision_error_is_shown_not_silent():
    rig = Rig([VisionError("AI の答えが読めませんでした")])
    rig.watch.start(0.0)
    rig.run(1)
    snap = rig.snap()
    assert snap["state"] == "waiting" and snap["message"] == "AI の答えが読めませんでした"
    assert snap["shots"][0]["error"] == "AI の答えが読めませんでした"
    assert rig.notifier.sent == [] and rig.driver.formulas == []


def test_unexpected_judge_error_is_shown():
    rig = Rig([RuntimeError("boom")])
    rig.watch.start(0.0)
    rig.run(1)
    assert rig.state() == "waiting" and "RuntimeError" in rig.snap()["message"]


def _rig_in(state):
    if state == "waiting":
        rig = Rig([0.0] * 4)
        rig.driver.set_status("executing")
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
def test_session_stop_halts_from_every_state(state):
    rig = _rig_in(state)
    alerts = rig.snap()["alerts"]
    formulas, sent = len(rig.driver.formulas), len(rig.notifier.sent)
    rig.watch.on_session_stop()
    rig.driver.set_status("idle")
    rig.run(0.1)
    assert rig.state() == "off"
    rig.run(200)
    assert len(rig.driver.formulas) == formulas and len(rig.notifier.sent) == sent
    assert rig.snap()["alerts"] == alerts


def test_stop_button_then_start_again():
    rig = Rig([0.0] * 8)
    rig.watch.start(0.0)
    rig.run(0.1)
    rig.watch.on_session_stop()                   # 止めの合図が残っていても
    rig.watch.stop()
    assert rig.state() == "off"
    rig.watch.start(rig.t)                        # 始め直せば見守る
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
    assert set(snap) == {"state", "next_scan_in", "message", "vision", "shots", "alerts", "camera"}
    assert snap["vision"] == "偽物" and snap["camera"] is None and snap["next_scan_in"] is None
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


def test_end_to_end_with_fake_go2_still_camera_and_fake_vision(tmp_path):
    """本物の Session と偽の Go2 で一周し、偽のカメラを「倒れている人」にすると連絡が 1 件出る。
    StillCamera は本物の time.monotonic を返す。シミュレーションの時刻（0 から）より必ず新しいので、
    写真の新しさの判定はここでは確かめない（上のテストで確かめる）。"""
    link = DirectSimLink(SimGo2())
    session = Session(link, FakeLLM([]), None, tmp_path, background=False)
    cam = StillCamera(placeholder_images(), "standing_person")
    notifier = MockNotifier()
    watch = Watch(session, cam, FakeVision(cam.current), notifier, WatchConfig(confirm_s=1.0), "偽物")
    session.add_stop_listener(watch.on_session_stop)

    def drive(seconds, dt=0.1):
        end = link.now + seconds
        while link.now < end - 1e-9:
            now = round(link.now + dt, 6)
            link.advance(now)
            session.tick(now)
            watch.step(now)

    watch.start(link.now)
    drive(60)
    snap = watch.snapshot(link.now)
    assert snap["state"] == "waiting", snap["message"]
    assert len(snap["shots"]) == 4 and notifier.sent == []
    assert session.status() == "done" and session.snapshot()["formula"] == TURN_FORMULA

    cam.select("fallen_person")
    watch.scan_now(link.now)
    drive(5)
    assert watch.snapshot(link.now)["state"] == "alerted"
    assert len(notifier.sent) == 1 and notifier.sent[0].likelihood == 0.9

    session.stop()                                # 止めると見守りも止まる
    drive(0.2)
    assert watch.snapshot(link.now)["state"] == "off"


# ---------------- 最終レビューで見つかった穴 ----------------

def test_stop_while_the_ai_answers_a_confirm_sends_nothing():
    rig = Rig([0.9], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(0.2)
    assert rig.state() == "confirming"

    def judge(img, ct):
        rig.watch.on_session_stop()               # 「止まって」が AI の返事を待つ間に来た
        return Verdict(True, 0.9, "x")
    rig.watch.judge = judge
    rig.run(1.5)
    assert rig.notifier.sent == [] and rig.state() == "off"


def test_stop_while_the_ai_answers_a_scan_shot_turns_nothing():
    rig = Rig()

    def judge(img, ct):
        rig.watch.on_session_stop()
        return Verdict(False, 0.0, "x")
    rig.watch.judge = judge
    rig.watch.start(0.0)
    rig.run(1)
    assert rig.driver.formulas == [] and rig.state() == "off"


def test_turn_is_refused_when_the_session_moved_on():
    # Session の stop（generation が進む）が、止めの合図より先に旋回の頼みとぶつかっても受け付けない
    rig = Rig([0.0] * 4)
    rig.watch.start(0.0)
    rig.run(0.1)                                  # 1 枚目のあと、次は旋回
    rig.driver.gen += 1
    rig.run(0.1)
    assert rig.driver.formulas == []


def test_start_does_not_swallow_a_session_stop():
    rig = Rig([0.0] * 4)
    rig.driver.set_status("executing")
    rig.watch.start(0.0)
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "waiting"
    rig.watch.on_session_stop()
    rig.watch.start(rig.t)                        # 別のタブから「始める」
    rig.run(0.1, finish_turns=False)
    assert rig.state() == "off"


def test_confirm_waits_while_busy_and_rescans_if_the_go2_moved():
    rig = Rig([0.9, 0.0, 0.0, 0.0, 0.0], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0)
    rig.run(0.2)
    assert rig.state() == "confirming"
    rig.driver.set_status("executing")            # 声の指示で Go2 が動いている
    rig.driver.gen += 1
    rig.run(2, finish_turns=False)
    assert rig.state() == "confirming" and len(rig.judge.calls) == 1   # 動いている間は撮らない
    rig.driver.set_status("done")
    rig.run(0.1)
    snap = rig.snap()
    assert snap["state"] == "waiting" and snap["next_scan_in"] == 0.0
    assert "やり直します" in snap["message"]
    rig.run(0.1)
    assert len(rig.judge.calls) == 2 and rig.notifier.sent == []
