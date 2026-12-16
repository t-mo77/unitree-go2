"""追従のアプリに足した、倒れの確かめの API と画面（voice_ltl/follow.py の fall=）。"""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from voice_ltl import follow
from voice_ltl.follow_fall import FallCheck, FallConfig, PageSpeaker
from voice_ltl.notify import MockNotifier
from voice_ltl.reply_judge import FakeReplyJudge, ReplyVerdict
from voice_ltl.still_images import StillCamera, placeholder_images
from voice_ltl.vision import FakeVision

PAGE = "http://localhost:8810"


def real_check():
    track = SimpleNamespace(owner=threading.Event(), waiting=True, person=SimpleNamespace(walking=False))
    cam = StillCamera(placeholder_images(), "fallen_person")
    check = FallCheck(track, cam, FakeVision(cam.current), FakeReplyJudge(), [PageSpeaker()], MockNotifier(),
                      FallConfig(settle_s=0.1), "偽物")
    return check, cam


def asking(check):
    t = 0.0
    for _ in range(10):
        t += 0.1
        check.step(t)
    assert check.listening()
    return check


def client(track, fall, transcribe=None, origin=PAGE):
    app = follow.create_follow_app(track, 8810, Mock(), transcribe=transcribe, fall=fall)
    headers = {"origin": origin} if origin else {}
    return TestClient(app, base_url=PAGE, headers=headers)


def test_without_fall_nothing_changes():
    c = client(Mock(), None)
    assert c.get("/api/config").json()["fall"] is False
    assert c.post("/api/fall/ack").status_code == 404
    assert c.get("/api/fall/shot/1").status_code == 404


def test_voice_while_listening_goes_to_the_fall_check():
    track = Mock()
    fall = Mock()
    fall.listening.return_value = True
    fall.hear.return_value = ReplyVerdict("help", "助けを求める言葉がありました", "words")
    c = client(track, fall, transcribe=lambda audio: "待って、助けて")
    result = c.post("/api/voice?voice_stop=0", content=b"audio").json()
    assert result["intent"] is None and result["text"] == "待って、助けて"
    assert "返事" in result["message"]
    fall.hear.assert_called_once_with("待って、助けて")
    track.stop.assert_not_called()
    track.sit.assert_not_called()
    track.stand.assert_not_called()


def test_voice_while_not_listening_is_unchanged():
    track = Mock()
    track.sit.return_value = "Go2 が座りました"
    fall = Mock()
    fall.listening.return_value = False
    c = client(track, fall, transcribe=lambda audio: "止まって")
    muted = c.post("/api/voice?voice_stop=0", content=b"audio")
    assert muted.json() == {"text": "止まって", "intent": None, "message": "音声停止はオフです"}
    track.stop.assert_not_called()
    track.sit.assert_not_called()
    assert c.post("/api/voice", content=b"audio").json()["intent"] == "stop"
    track.stop.assert_called_once_with(confirm=True)
    fall.hear.assert_not_called()


def test_fall_reply_endpoint():
    check, _ = real_check()
    c = client(Mock(), check)
    assert c.post("/api/fall/reply", json={"text": "大丈夫です"}).status_code == 409
    asking(check)
    r = c.post("/api/fall/reply", json={"text": "大丈夫です"})
    assert r.status_code == 200 and r.json()["kind"] == "ok"
    assert check.snapshot(1.0)["state"] == "watching"


def test_page_speech_audio_is_served_from_the_event_name():
    check, _ = real_check()
    c = client(Mock(), check)
    sound = asking(check).snapshot(1.0)["say"][-1]
    response = c.get(f"/api/fall/sound/{sound['name']}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF"
    assert c.get("/api/fall/sound/unknown").status_code == 404


def test_fall_ack_camera_shot_and_ws():
    check, cam = real_check()
    c = client(Mock(), check)
    asking(check)
    assert c.post("/api/fall/reply", json={"text": "助けて"}).json()["kind"] == "help"
    assert c.post("/api/fall/ack").status_code == 204
    assert c.post("/api/fall/camera", json={"name": "standing_person"}).status_code == 204
    assert cam.current() == "standing_person"
    assert c.post("/api/fall/camera", json={"name": "zzz"}).status_code == 400
    shot = check.snapshot(1.0)["shot"]
    r = c.get(f"/api/fall/shot/{shot['id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store"
    assert c.get("/api/fall/shot/9999").status_code == 404
    with c.websocket_connect("ws://localhost:8810/ws/fall") as ws:
        first = ws.receive_json()
    assert {"state", "say", "alerts", "listening"} <= set(first)
    assert first["say"][0]["text"].startswith("大丈夫ですか")


def test_camera_select_without_still_camera_is_404():
    check, _ = real_check()
    check.camera = SimpleNamespace(latest=lambda: None)
    assert client(Mock(), check).post("/api/fall/camera", json={"name": "x"}).status_code == 404


def test_config_says_fall_and_page_loads_the_script():
    check, _ = real_check()
    c = client(Mock(), check)
    assert c.get("/api/config").json()["fall"] is True
    page = c.get("/").text
    assert 'id="fall-card"' in page and "/static/follow_fall.js" in page


def test_fall_api_needs_the_page_origin():
    check, _ = real_check()
    assert client(Mock(), check, origin=None).post("/api/fall/ack").status_code == 403


def test_voice_heard_while_listening_counts_even_if_the_window_closed_during_transcription():
    track = Mock()
    fall = Mock()
    state = SimpleNamespace(transcribed=False)

    def transcribe(audio):
        state.transcribed = True                        # 書き起こしの間に、返事を待つ時間が終わる
        return "待って、助けて"
    fall.listening.side_effect = lambda: not state.transcribed
    fall.hear.return_value = ReplyVerdict("help", "x", "words")
    c = client(track, fall, transcribe=transcribe)
    assert c.post("/api/voice", content=b"audio").json()["intent"] is None
    fall.hear.assert_called_once()
    track.stop.assert_not_called()


def test_follow_camera_and_kind():
    node = Mock()
    cam = follow.follow_camera("fake", node, still=True)
    assert isinstance(cam, StillCamera) and cam.current() == "standing_person"
    assert not isinstance(follow.follow_camera("fake", node, still=False), StillCamera)
    assert follow.follow_kind({"SIM_KIND": " Gazebo "}, True) == "gazebo"
    assert follow.follow_kind({}, False) == "robot"
    import pytest
    with pytest.raises(ValueError):
        follow.follow_kind({"SIM_KIND": "gazeb0"}, True)
