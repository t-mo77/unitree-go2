"""家の中の見守り（voice_ltl/watch.py）を追尾のページ（voice_ltl/follow.py）で動かす。

- /watch の画面と API（create_follow_app の watch=）
- 見守りの旋回（WalkToUwb.turn_left）と、見守りの窓口（WatchMotion）
- 起動での組み立て（start_watch・make_watch）
"""
import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from go2_nl_control.actions import BALANCE_STAND, CLASSIC_WALK, LYING, MOVE, STAND_UP, STANDING, STOP_MOVE
from go2_nl_control.supervisor import CLEAR, SENSOR_LOST
from voice_ltl import follow
from voice_ltl.notify import MockNotifier
from voice_ltl.sensing import Reading
from voice_ltl.still_images import StillCamera, placeholder_images
from voice_ltl.vision import FakeVision
from voice_ltl.watch import MSG_FAKE_VISION_REFUSED, Watch, WatchConfig, make_watch

PAGE = "http://localhost:8810"
WS = "ws://localhost:8810/ws/watch"


def idle_track():
    """WatchMotion が読む WalkToUwb の値だけを持つ、追尾していない Go2。"""
    return SimpleNamespace(owner=None, standing_up=False, turning=False, turn_result=None, stop_epoch=0, moves=0)


class NoSelectCamera:
    def latest(self):
        return None


def make(camera=None, refuse=None, origin=PAGE, watch=True):
    track = idle_track()
    cam = camera if camera is not None else StillCamera(placeholder_images(), "fallen_person")
    name_of = getattr(cam, "current", lambda: "")
    w = Watch(follow.WatchMotion(track), cam, FakeVision(name_of), MockNotifier(), WatchConfig(),
              "偽物（画像の名前で判断）", refuse) if watch else None
    headers = {"origin": origin} if origin is not None else {}
    app = follow.create_follow_app(track, 8810, Mock(), watch=w)
    return TestClient(app, base_url=PAGE, headers=headers), w, track


# ---------------- 画面と API ----------------

def test_without_watch_nothing_changes():
    c, _, _ = make(watch=False)
    assert c.get("/watch").status_code == 404
    assert c.post("/api/watch/start").status_code == 404
    assert c.get("/").status_code == 200
    assert c.get("/api/config").json()["watch"] is False


def test_watch_page_served_and_linked_from_the_tracking_page():
    c, _, _ = make()
    r = c.get("/watch")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    assert "watch.js" in r.text and 'href="/"' in r.text
    assert c.get("/api/config").json()["watch"] is True
    assert 'href="/watch"' in c.get("/").text


def test_start_stop_now_ack():
    c, w, _ = make()
    assert c.post("/api/watch/start").status_code == 204
    assert w.snapshot(0.0)["state"] == "waiting"
    assert c.post("/api/watch/now").status_code == 204
    assert c.post("/api/watch/ack").status_code == 204
    assert c.post("/api/watch/stop").status_code == 204
    assert w.snapshot(0.0)["state"] == "off"


def test_start_refused_returns_409_with_reason():
    c, w, _ = make(refuse=MSG_FAKE_VISION_REFUSED)
    r = c.post("/api/watch/start")
    assert r.status_code == 409 and r.json()["detail"] == MSG_FAKE_VISION_REFUSED
    assert w.snapshot(0.0)["state"] == "off"


def test_camera_select():
    c, w, _ = make()
    assert c.post("/api/watch/camera", json={"name": "standing_person"}).status_code == 204
    assert w.snapshot(0.0)["camera"]["current"] == "standing_person"
    assert c.post("/api/watch/camera", json={"name": "zzz"}).status_code == 400
    assert c.post("/api/watch/camera", json={}).status_code == 422


def test_camera_select_without_still_camera():
    c, _, _ = make(camera=NoSelectCamera())
    assert c.post("/api/watch/camera", json={"name": "standing_person"}).status_code == 404


def test_shot_image_and_missing():
    c, w, _ = make()
    w.start(0.0)
    w.step(0.1)                                   # 1 枚撮って偽の AI が判断する
    shot = w.snapshot(0.1)["shots"][0]
    r = c.get(f"/api/watch/shot/{shot['id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store"
    assert r.content == placeholder_images()["fallen_person"][1]
    assert c.get("/api/watch/shot/99999").status_code == 404


def test_history_route_lists_events_and_their_photos():
    c, w, _ = make()
    assert c.get("/api/watch/history").json() == {"rev": 0, "events": []}
    w.start(0.0)
    w.step(0.1)                                   # 「倒れている人」の絵で、確かめに回る
    r = c.get("/api/watch/history")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["rev"] == 2 and [e["kind"] for e in body["events"]] == ["start", "suspect"]
    shot = body["events"][1]["shots"][0]
    assert c.get(f"/api/watch/shot/{shot['id']}").status_code == 200


def test_live_route_sends_the_cameras_latest_picture():
    c, _, _ = make()
    r = c.get("/api/watch/live")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store" and float(r.headers["x-frame-age"]) < 1.0
    assert r.content == placeholder_images()["fallen_person"][1]
    c, _, _ = make(camera=NoSelectCamera())       # まだ写真が無い
    r = c.get("/api/watch/live")
    assert r.status_code == 204 and r.headers["cache-control"] == "no-store"


def test_watch_reads_refuse_other_hosts():
    c, _, _ = make(origin=None)
    for path in ("/api/watch/history", "/api/watch/live"):
        assert c.get(path, headers={"host": "evil.example:8810"}).status_code in (400, 403)


def test_watch_page_shows_the_tracking_camera_when_given():
    track = idle_track()
    own = StillCamera(placeholder_images(), "fallen_person")
    tracking = StillCamera(placeholder_images(), "standing_person")
    w = Watch(follow.WatchMotion(track), own, FakeVision(own.current), MockNotifier(), WatchConfig(), "偽物")
    app = follow.create_follow_app(track, 8810, Mock(), camera=tracking, watch=w)
    c = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    assert c.get("/api/watch/live").content == placeholder_images()["standing_person"][1]
    assert c.post("/api/watch/camera", json={"name": "empty_room"}).status_code == 204
    assert tracking.current() == "empty_room" and own.current() == "fallen_person"
    with c.websocket_connect(WS) as ws:
        snap = ws.receive_json()
    assert snap["camera"]["current"] == "empty_room"
    assert snap["follow"] == {"following": False, "walking": False, "waiting": False, "fall": None}


def test_ws_watch_sends_snapshot_and_the_go2_status():
    c, _, track = make()
    with c.websocket_connect(WS) as ws:
        first = ws.receive_json()
    assert first["state"] == "off" and first["motion_status"] == "idle"
    assert first["vision"] == "偽物（画像の名前で判断）"
    assert first["camera"]["current"] == "fallen_person"
    track.owner = threading.Event()               # 追尾が始まった
    with c.websocket_connect(WS) as ws:
        assert ws.receive_json()["motion_status"] == "busy"


@pytest.mark.parametrize("path", ["/api/watch/start", "/api/watch/stop", "/api/watch/now",
                                  "/api/watch/ack"])
def test_watch_api_needs_page_origin(path):
    c, w, _ = make(origin=None)
    assert c.post(path).status_code == 403
    assert w.snapshot(0.0)["state"] == "off"


def test_watch_api_refuses_other_origin():
    c, _, _ = make(origin="http://evil.example")
    assert c.post("/api/watch/start").status_code == 403


# ---------------- 旋回（WalkToUwb.turn_left）と WatchMotion ----------------

class TurnLink:
    """その場で回る Go2 の代わり。Move の z を rate 倍の速さで積む（テストを速くするため）。
    StandUp → BalanceStand で立つ。"""

    obstacle_authority = "pc"

    def __init__(self, posture=STANDING, rate=5.0):
        self.lock = threading.Lock()
        self._posture = posture
        self.rate = rate
        self.yaw = 0.0
        self.z = 0.0
        self.t = time.monotonic()
        self.sent = []
        self.fresh = True   # /sportmodestate が届いている
        self.classic = True  # 立っているとき ClassicWalk か

    def _advance(self):
        now = time.monotonic()
        self.yaw += self.z * (now - self.t) * self.rate
        self.t = now

    def spin_once(self):
        pass

    def state_fresh(self, now):
        return self.fresh

    def posture(self):
        return self._posture

    def error_code(self):
        if self._posture != STANDING:
            return 0
        return follow.CLASSIC if self.classic else 1013   # 1013：バランス立ち

    def pose(self):
        with self.lock:
            self._advance()
            return (0.0, 0.0, self.yaw)

    def reading(self, now):
        # 追尾のページの RosLink は LiDAR を購読しない（subscribe_lidar=False）。シミュレーション
        # （obstacle_authority="pc"）では、点群が来ないので、いつも途切れと答える
        return Reading(SENSOR_LOST, SENSOR_LOST, None, None)

    def send(self, command):
        with self.lock:
            self._advance()
            self.sent.append(command.api_id)
            if command.api_id == MOVE:
                self.z = command.parameter["z"]
            elif command.api_id == STOP_MOVE:
                self.z = 0.0
            elif command.api_id == BALANCE_STAND:
                self._posture = STANDING
            elif command.api_id == CLASSIC_WALK:
                self.classic = command.parameter["data"]


def turner(posture=STANDING):
    positions = Mock()
    positions.measurement.return_value = (3.0, 0.0)
    positions.stationary_after.return_value = True
    return follow.WalkToUwb(TurnLink(posture), positions, side=follow.side_config({"FOLLOW_SIDE": "behind"}))


def wait_turn(track, timeout=5.0):
    deadline = time.monotonic() + timeout
    while track.turning:
        assert time.monotonic() < deadline, "旋回が終わりません"
        time.sleep(0.01)


def test_turn_left_turns_ninety_degrees_and_stops():
    track = turner()
    motion = follow.WatchMotion(track)
    assert motion.status() == "idle"
    gen = motion.turn_left(90.0, motion.generation())
    assert gen == 1 == motion.generation()
    assert motion.status() == "busy"
    wait_turn(track)
    assert motion.status() == "done"
    assert 89.0 <= abs(track.link.yaw) * 180 / 3.141592653589793 < 135.0
    assert track.link.sent[-1] == STOP_MOVE and track.link.z == 0.0
    assert MOVE in track.link.sent


def test_turn_holds_while_the_go2_state_is_not_arriving():
    # 旋回は /sportmodestate の向きで測る。途切れている間は回らずに待ち、届けば続ける（LiDAR は見ない）
    track = turner()
    motion = follow.WatchMotion(track)
    motion.turn_left(90.0, motion.generation())
    track.link.fresh = False
    time.sleep(0.3)
    held = track.link.pose()[2]
    time.sleep(0.3)
    assert track.turning and track.link.z == 0.0 and track.link.pose()[2] == held
    track.link.fresh = True
    wait_turn(track)
    assert motion.status() == "done"
    assert 89.0 <= abs(track.link.yaw) * 180 / 3.141592653589793 < 135.0


def test_turn_left_stands_up_first_from_lying(monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "stand", SimpleNamespace(sequence=((STAND_UP, 0), (BALANCE_STAND, 0))))
    track = turner(LYING)
    assert track.turn_left(90.0) is True
    wait_turn(track)
    assert track.turn_result == "done"
    assert track.link.sent[:2] == [STAND_UP, BALANCE_STAND]


def test_turn_from_lying_keeps_classic_walk_off_when_it_is_off(monkeypatch):
    # 歩行モードで ClassicWalk を外していれば、見回しで立つときも ClassicWalk に入れない（「立つ」と同じ）
    monkeypatch.setitem(follow.ACTIONS, "stand",
                        SimpleNamespace(sequence=((STAND_UP, 0), (BALANCE_STAND, 0)) + follow.TO_CLASSIC))
    track = turner(LYING)
    track.classic_walk = False
    assert track.turn_left(90.0) is True
    wait_turn(track)
    assert track.turn_result == "done"
    assert track.link.sent[:2] == [STAND_UP, BALANCE_STAND] and CLASSIC_WALK not in track.link.sent


def test_changing_the_walk_mode_takes_over_from_a_turn(monkeypatch):
    monkeypatch.setattr(follow, "CLASSIC_WAIT_S", 0.01)
    track = turner()
    track.link.rate = 0.01
    motion = follow.WatchMotion(track)
    assert motion.turn_left(90.0, 0) == 1
    time.sleep(0.2)
    # 歩行モードの切り替えも人の操作：旋回を止めてから切り替え、見守りはすぐには回り直さない
    assert track.set_walk_mode("normal") == "ClassicWalk を解除しました"
    assert not track.turning and track.turn_result == "stopped"
    assert motion.generation() == 2 and track.link.classic is False
    assert motion.stop_count() == 0


def test_turn_is_refused_while_following_or_after_another_move():
    track = turner()
    motion = follow.WatchMotion(track)
    assert motion.turn_left(90.0, motion.generation() + 1) is None      # 間に人の操作があった
    track.owner = threading.Event()                                     # 追尾中
    assert motion.status() == "busy"
    assert motion.turn_left(90.0, motion.generation()) is None
    assert track.link.sent == []


def test_a_go2_in_an_unknown_posture_cannot_turn():
    track = turner(posture="UNKNOWN")
    with pytest.raises(RuntimeError, match="伏せさせて"):
        track.turn_left(90.0)
    assert not track.turning and track.moves == 0


def test_stop_halts_a_turn_and_counts_as_a_stop():
    track = turner()
    track.link.rate = 0.01                       # ほとんど回らない：止めるまで回り続ける
    motion = follow.WatchMotion(track)
    assert motion.turn_left(90.0, 0) == 1
    time.sleep(0.2)
    track.stop(confirm=True)
    wait_turn(track)
    assert motion.stop_count() == 1
    assert track.turn_result == "stopped"
    assert track.link.sent[-1] == STOP_MOVE


def test_following_takes_over_from_a_turn():
    track = turner()
    track.link.rate = 0.01
    motion = follow.WatchMotion(track)
    assert motion.turn_left(90.0, 0) == 1
    time.sleep(0.2)
    owner = threading.Event()
    track.start(owner)                           # 「追尾開始」：旋回を止めてから追尾する
    try:
        assert not track.turning and track.turn_result == "stopped"
        assert motion.generation() == 2 and motion.status() == "busy"
        assert motion.stop_count() == 0          # 人の操作は止める操作ではない（見守りは続く）
    finally:
        track.stop(owner)


# ---------------- 見守り・旋回・偽のカメラを通して ----------------

def test_watch_looks_around_and_alerts_through_the_tracking_go2():
    track = turner()
    motion = follow.WatchMotion(track)
    cam = StillCamera(placeholder_images(), "standing_person")
    notifier = MockNotifier()
    watch = Watch(motion, cam, FakeVision(cam.current), notifier,
                  WatchConfig(confirm_s=0.2, settle_s=0.0), "偽物")

    def drive(until, timeout=20.0):
        deadline = time.monotonic() + timeout
        while not until():
            assert time.monotonic() < deadline, watch.snapshot(time.monotonic())
            watch.step(time.monotonic())
            time.sleep(0.01)

    watch.start(time.monotonic())
    drive(lambda: len(watch.snapshot(0.0)["shots"]) == 4 and watch.snapshot(0.0)["state"] == "waiting")
    assert notifier.sent == [] and track.moves == 3 and motion.status() == "done"

    cam.select("fallen_person")
    watch.scan_now(time.monotonic())
    drive(lambda: watch.snapshot(0.0)["state"] == "alerted")
    assert len(notifier.sent) == 1 and notifier.sent[0].likelihood == 0.9

    track.stop(confirm=True)                     # 画面の「止まる」
    watch.step(time.monotonic())
    assert watch.snapshot(0.0)["state"] == "off"


# ---------------- 起動での組み立て ----------------

class DummyCamera:
    def __init__(self, *a):
        self.closed = False

    def latest(self):
        return None

    def close(self):
        self.closed = True


@pytest.mark.parametrize("kind,vision,refused", [
    ("robot", "fake", True), ("gazebo", "fake", True),
    ("robot", "openrouter", False), ("fake", "fake", False),
])
def test_make_watch_refuses_the_fake_ai_off_the_fake_go2(tmp_path, kind, vision, refused):
    w = make_watch(WatchConfig(), {"WATCH_VISION": vision, "OPENROUTER_API_KEY": "k"}, kind,
                   follow.WatchMotion(idle_track()), tmp_path / "none", camera=DummyCamera())
    reason = w.start(0.0)
    assert (reason == MSG_FAKE_VISION_REFUSED) is refused
    assert (w.snapshot(0.0)["state"] == "off") is refused


def test_make_watch_shares_the_tracking_camera_off_the_fake_go2(tmp_path):
    shared = DummyCamera()
    w = make_watch(WatchConfig(), {"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k"}, "robot",
                   follow.WatchMotion(idle_track()), tmp_path / "none", camera=shared)
    assert w.camera is shared
    w.close()
    assert not shared.closed                     # 閉じるのは追尾のページ
    fake = make_watch(WatchConfig(), {"WATCH_VISION": "fake"}, "fake", follow.WatchMotion(idle_track()),
                      tmp_path / "none", camera=shared)
    assert isinstance(fake.camera, StillCamera) and fake.camera.current() == "fallen_person"


def test_start_watch_runs_without_the_watch_when_it_cannot_be_made(monkeypatch, caplog):
    def broken(*a, **kw):
        raise OSError("カメラがありません")
    monkeypatch.setattr(follow, "make_watch", broken)
    caplog.set_level(logging.ERROR, logger="voice_ltl.follow")
    assert follow.start_watch(WatchConfig(), "robot", idle_track(), DummyCamera(), threading.Event()) is None
    assert any("見守りは使えません" in r.getMessage() for r in caplog.records)


def test_start_watch_stops_on_a_bad_setting(monkeypatch):
    monkeypatch.setenv("WATCH_VISION", "nonsense")
    with pytest.raises(ValueError):
        follow.start_watch(WatchConfig(), "fake", idle_track(), DummyCamera(), threading.Event())


def test_start_watch_loops_until_stopped(monkeypatch):
    monkeypatch.setenv("WATCH_VISION", "fake")
    stop = threading.Event()
    watch = follow.start_watch(WatchConfig(), "fake", turner(), DummyCamera(), stop)
    try:
        assert watch is not None and watch.start(time.monotonic()) is None
        deadline = time.monotonic() + 5
        while not watch.snapshot(0.0)["shots"]:
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        stop.set()
        watch.close()
