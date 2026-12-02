"""見守りの画面と API（server.create_app の watch=）。"""
import pytest
from fastapi.testclient import TestClient

from sim.sim_core import SimGo2
from voice_ltl.camera import StillCamera, placeholder_images
from voice_ltl.llm import FakeLLM
from voice_ltl.notify import MockNotifier
from voice_ltl.server import create_app
from voice_ltl.session import DirectSimLink, Session
from voice_ltl.vision import FakeVision
from voice_ltl.watch import Watch, WatchConfig

PAGE = "http://localhost:8810"
WS = "ws://localhost:8810/ws/watch"
REFUSE = "実機では偽の AI は使えません（env.txt の WATCH_VISION=openrouter）"


class NoSelectCamera:
    def latest(self):
        return None


def make(tmp_path, camera=None, refuse=None, origin=PAGE, watch=True):
    sess = Session(DirectSimLink(SimGo2()), FakeLLM([]), None, tmp_path, background=False)
    cam = camera if camera is not None else StillCamera(placeholder_images(), "fallen_person")
    name_of = getattr(cam, "current", lambda: "")
    w = Watch(sess, cam, FakeVision(name_of), MockNotifier(), WatchConfig(), "偽物（画像の名前で判断）",
              refuse) if watch else None
    headers = {"origin": origin} if origin is not None else {}
    client = TestClient(create_app(sess, sim=None, page_port=8810, watch=w), base_url=PAGE, headers=headers)
    return client, w, sess


def test_without_watch_nothing_changes(tmp_path):
    c, _, _ = make(tmp_path, watch=False)
    assert c.get("/watch").status_code == 404
    assert c.post("/api/watch/start").status_code == 404
    assert c.get("/").status_code == 200


def test_watch_page_served(tmp_path):
    c, _, _ = make(tmp_path)
    r = c.get("/watch")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    assert "watch.js" in r.text


def test_index_links_to_watch(tmp_path):
    c, _, _ = make(tmp_path)
    assert 'href="/watch"' in c.get("/").text


def test_start_stop_now_ack(tmp_path):
    c, w, _ = make(tmp_path)
    assert c.post("/api/watch/start").status_code == 204
    assert w.snapshot(0.0)["state"] == "waiting"
    assert c.post("/api/watch/now").status_code == 204
    assert c.post("/api/watch/ack").status_code == 204
    assert c.post("/api/watch/stop").status_code == 204
    assert w.snapshot(0.0)["state"] == "off"


def test_start_refused_returns_409_with_reason(tmp_path):
    c, w, _ = make(tmp_path, refuse=REFUSE)
    r = c.post("/api/watch/start")
    assert r.status_code == 409 and r.json()["detail"] == REFUSE
    assert w.snapshot(0.0)["state"] == "off"


def test_camera_select(tmp_path):
    c, w, _ = make(tmp_path)
    assert c.post("/api/watch/camera", json={"name": "standing_person"}).status_code == 204
    assert w.snapshot(0.0)["camera"]["current"] == "standing_person"
    assert c.post("/api/watch/camera", json={"name": "zzz"}).status_code == 400
    assert c.post("/api/watch/camera", json={}).status_code == 422


def test_camera_select_without_still_camera(tmp_path):
    c, _, _ = make(tmp_path, camera=NoSelectCamera())
    assert c.post("/api/watch/camera", json={"name": "standing_person"}).status_code == 404


def test_shot_image_and_missing(tmp_path):
    c, w, _ = make(tmp_path)
    w.start(0.0)
    w.step(0.1)                                   # 1 枚撮って偽の AI が判断する
    shot = w.snapshot(0.1)["shots"][0]
    r = c.get(f"/api/watch/shot/{shot['id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store"
    assert r.content == placeholder_images()["fallen_person"][1]
    assert c.get("/api/watch/shot/99999").status_code == 404


def test_ws_watch_sends_snapshot(tmp_path):
    c, _, _ = make(tmp_path)
    with c.websocket_connect(WS) as ws:
        first = ws.receive_json()
    assert first["state"] == "off" and first["session_status"] == "idle"
    assert first["vision"] == "偽物（画像の名前で判断）"
    assert first["camera"]["current"] == "fallen_person"


@pytest.mark.parametrize("path", ["/api/watch/start", "/api/watch/stop", "/api/watch/now",
                                  "/api/watch/ack"])
def test_watch_api_needs_page_origin(tmp_path, path):
    c, w, _ = make(tmp_path, origin=None)
    assert c.post(path).status_code == 403
    assert w.snapshot(0.0)["state"] == "off"


def test_watch_api_refuses_other_origin(tmp_path):
    c, _, _ = make(tmp_path, origin="http://evil.example")
    assert c.post("/api/watch/start").status_code == 403


# ---------------- _serve：見守りを作る（ROS は偽物） ----------------
import logging
import sys
import types

import voice_ltl.server as server


def _fake_serve(monkeypatch, tmp_path, sim, wait_error=None):
    class FakeRosLink:
        def __init__(self, perception):
            self.node = None

        def wait_ready(self, timeout_s=5.0):
            if wait_error:
                raise RuntimeError(wait_error)

        def other_senders(self):
            return 0

        def close(self, stop_times=3):
            pass

    served = {}
    ros_link = types.ModuleType("voice_ltl.ros_link")
    ros_link.RosLink, ros_link.SimControl = FakeRosLink, lambda node: None
    stt = types.ModuleType("voice_ltl.stt")
    stt.Transcriber = lambda model: (lambda audio: "")
    monkeypatch.setitem(sys.modules, "voice_ltl.ros_link", ros_link)
    monkeypatch.setitem(sys.modules, "voice_ltl.stt", stt)
    monkeypatch.setattr(server, "make_llm", lambda env: FakeLLM([]))
    monkeypatch.setattr(server, "WORKDIR", tmp_path)
    monkeypatch.setattr(server, "WATCH_SAMPLES", tmp_path / "no_samples")
    monkeypatch.setattr(server, "control_loop", lambda link, session, stop: None)
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: served.update(app=app, **kw))
    monkeypatch.setenv("SIM", sim)
    monkeypatch.setenv("GO2_UI_PORT", "9123")
    for name in ("WATCH_VISION", "WATCH_INTERVAL_S", "WATCH_CONFIRM_S", "WATCH_SUSPECT",
                 "WATCH_MIN_CONFIDENCE", "SIM_KIND"):
        monkeypatch.delenv(name, raising=False)
    return served


def test_serve_fake_go2_has_the_watch(monkeypatch, tmp_path, caplog):
    served = _fake_serve(monkeypatch, tmp_path, "1")
    caplog.set_level(logging.INFO, logger="voice_ltl.server")
    server._serve()
    c = TestClient(served["app"], base_url="http://localhost:9123")
    assert c.get("/watch").status_code == 200
    assert any("/watch（AI: 偽物（画像の名前で判断））" in r.getMessage() for r in caplog.records)


def test_serve_runs_without_the_watch_when_its_camera_fails(monkeypatch, tmp_path, caplog):
    # SIM=0 で ROS が偽物：実機のカメラ（VideoHubCamera）は作れない。声の操作は動き続ける
    served = _fake_serve(monkeypatch, tmp_path, "0")
    caplog.set_level(logging.INFO, logger="voice_ltl.server")
    server._serve()
    c = TestClient(served["app"], base_url="http://localhost:9123")
    assert c.get("/").status_code == 200
    assert c.get("/watch").status_code == 404
    assert any(r.levelno == logging.ERROR and "見守りは使えません" in r.getMessage() for r in caplog.records)


def test_serve_makes_no_watch_when_the_go2_is_missing(monkeypatch, tmp_path):
    _fake_serve(monkeypatch, tmp_path, "1", wait_error="Go2 が見つかりません")
    made = []
    monkeypatch.setattr(server, "make_watch", lambda *a: made.append(a))
    with pytest.raises(SystemExit):
        server._serve()
    assert made == []


def test_serve_exits_on_a_bad_watch_setting(monkeypatch, tmp_path, caplog):
    _fake_serve(monkeypatch, tmp_path, "1")
    monkeypatch.setenv("WATCH_SUSPECT", "2")
    with pytest.raises(SystemExit):
        server._serve()
    assert any("WATCH_SUSPECT" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("kind,vision,refused", [
    ("robot", "fake", True), ("gazebo", "fake", True),
    ("robot", "openrouter", False), ("fake", "fake", False),
])
def test_make_watch_refuses_the_fake_ai_off_the_fake_go2(monkeypatch, tmp_path, kind, vision, refused):
    import voice_ltl.camera as camera

    class Dummy:
        def __init__(self, *a):
            pass

        def latest(self):
            return None

        def close(self):
            pass

    monkeypatch.setattr(camera, "SimCamera", Dummy)
    monkeypatch.setattr(camera, "VideoHubCamera", Dummy)
    monkeypatch.setattr(server, "WATCH_SAMPLES", tmp_path / "none")
    sess = Session(DirectSimLink(SimGo2()), FakeLLM([]), None, tmp_path, background=False)
    w = server.make_watch({"WATCH_VISION": vision, "OPENROUTER_API_KEY": "k"}, kind,
                          types.SimpleNamespace(node=None), sess)
    reason = w.start(0.0)
    assert (reason == server.MSG_FAKE_VISION_REFUSED) is refused
    assert (w.snapshot(0.0)["state"] == "off") is refused
