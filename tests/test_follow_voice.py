"""追尾のページの声の操作の受け口（POST /api/voice）と、その中の VoiceListener・Transcriber.load。

faster-whisper は読み込まない：transcriber は文を返すだけの関数で、Transcriber.load は偽の
WhisperModel で確かめる。
"""

import threading
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from voice_ltl import follow
from voice_ltl.stt import Transcriber
from voice_ltl.voice_command import MAX_VOICE_BYTES, MODEL_LOADING, VoiceListener

PAGE = "http://localhost:8810"
AUDIO = b"RIFF....WAVE"  # 中身は見ない（transcriber が偽物）


def _client(track, voice):
    app = follow.create_follow_app(track, 8810, Mock(), voice=voice)
    return TestClient(app, base_url=PAGE, headers={"Origin": PAGE})


def _hearing(text):
    return VoiceListener(lambda audio: text)


def _post(client, body=AUDIO):
    return client.post("/api/voice", content=body, headers={"Content-Type": "audio/wav"})


def test_voice_disabled_is_503():
    response = _post(_client(Mock(), None))
    assert response.status_code == 503
    assert response.json() == {"message": "声の操作は使えません"}


def test_come_is_returned_and_does_not_start():
    track = Mock()
    response = _post(_client(track, _hearing("来て")))
    assert response.status_code == 200
    assert response.json() == {"text": "来て", "command": "come", "message": "「来て」を聞き取りました"}
    track.start.assert_not_called()
    track.stop.assert_not_called()


def test_stop_stops_the_track_on_the_server():
    track = Mock()
    response = _post(_client(track, _hearing("止まって")))
    assert response.status_code == 200
    assert response.json() == {"text": "止まって", "command": "stop", "message": "「止まって」で止めました"}
    track.stop.assert_called_once_with(confirm=True)
    track.start.assert_not_called()


def test_stop_failure_is_reported_not_raised():
    track = Mock()
    track.stop.side_effect = RuntimeError("X")
    response = _post(_client(track, _hearing("止まって")))
    assert response.status_code == 200
    assert response.json() == {"text": "止まって", "command": "stop", "message": "X"}
    track.stop.assert_called_once_with(confirm=True)


def test_other_words_do_nothing():
    track = Mock()
    response = _post(_client(track, _hearing("今日はいい天気")))
    assert response.status_code == 200
    assert response.json() == {"text": "今日はいい天気", "command": None,
                                "message": "反応する言葉ではありませんでした"}
    track.stop.assert_not_called()
    track.start.assert_not_called()


def test_transcriber_error_is_a_message():
    def broken(audio):
        raise OSError("モデルを読めません")

    track = Mock()
    response = _post(_client(track, VoiceListener(broken)))
    assert response.status_code == 200
    data = response.json()
    assert data["command"] is None and data["text"] == ""
    assert "聞き取れませんでした" in data["message"]
    assert data["error"] == data["message"]
    track.stop.assert_not_called()
    track.start.assert_not_called()


def test_too_large_is_413():
    heard = []
    voice = VoiceListener(lambda audio: heard.append(audio) or "")
    track = Mock()
    client = _client(track, voice)
    response = _post(client, b"\0" * (MAX_VOICE_BYTES + 1))
    assert response.status_code == 413
    assert response.json() == {"message": "音声が長すぎます"}
    assert heard == []
    track.stop.assert_not_called()
    assert _post(client, b"\0" * MAX_VOICE_BYTES).status_code == 200   # ちょうど上限は受ける


def test_other_origin_is_403():
    track = Mock()
    heard = []
    client = _client(track, VoiceListener(lambda audio: heard.append(audio) or "止まって"))
    no_origin = TestClient(client.app, base_url=PAGE)
    assert _post(no_origin).status_code == 403
    assert client.post("/api/voice", content=AUDIO,
                       headers={"Origin": "https://evil.example"}).status_code == 403
    assert heard == []
    track.stop.assert_not_called()


def test_config_says_voice():
    assert _client(Mock(), _hearing("")).get("/api/config").json()["voice"] is True
    assert _client(Mock(), None).get("/api/config").json()["voice"] is False


def test_listener_runs_one_at_a_time():
    lock = threading.Lock()
    running = 0
    most = 0

    def slow(audio):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return "来て"

    listener = VoiceListener(slow)
    results = []
    threads = [threading.Thread(target=lambda: results.append(listener.hear(AUDIO))) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert most == 1
    assert results == [{"text": "来て", "command": "come"}] * 4


def test_listener_warm_up_loads_once_and_keeps_errors_in_the_log(caplog):
    transcriber = Mock(return_value="来て")
    listener = VoiceListener(transcriber)
    listener.warm_up()
    transcriber.load.assert_called_once_with()
    transcriber.load.side_effect = OSError("ネットがありません")
    listener.warm_up()                     # 例外は外に出さない
    assert "ネットがありません" in caplog.text
    VoiceListener(lambda audio: "").warm_up()   # load の無い transcriber は何もしない


def test_voice_heard_while_the_model_loads_is_answered_at_once():
    """先読み（warm_up）でモデルを読んでいる間（初回はダウンロードで数分）に届いた声は、待たせずに
    読み込み中の文を返す。待たせると、読み終わってから「止まって」を実行し、その間にボタンで
    始めた追尾を止めてしまう。"""
    loading = threading.Event()
    release = threading.Event()

    class SlowToLoad:
        def load(self):
            loading.set()
            release.wait(5)

        def __call__(self, audio):
            return "止まって"

    listener = VoiceListener(SlowToLoad())
    warm = threading.Thread(target=listener.warm_up)
    warm.start()
    try:
        assert loading.wait(5)
        track = Mock()
        client = _client(track, listener)
        response = _post(client)
        assert response.status_code == 200
        assert response.json() == {"text": "", "command": None, "error": MODEL_LOADING,
                                   "message": MODEL_LOADING}
        assert "読み込んでいます" in MODEL_LOADING
        track.stop.assert_not_called()
    finally:
        release.set()
        warm.join(5)
    assert _post(client).json()["command"] == "stop"   # 読み終わったら聞く
    track.stop.assert_called_once_with(confirm=True)


def test_transcriber_load_is_idempotent(monkeypatch):
    faster_whisper = pytest.importorskip("faster_whisper")
    made = []

    class FakeModel:
        def __init__(self, *args, **kwargs):
            made.append((args, kwargs))

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    transcriber = Transcriber("tiny", cpu_threads=2)
    assert transcriber.last_load_seconds is None
    transcriber.load()
    first = transcriber._model
    transcriber.load()
    assert len(made) == 1 and transcriber._model is first
    args, kwargs = made[0]
    assert args == ("tiny",)
    assert kwargs["cpu_threads"] == 2 and kwargs["compute_type"] == "int8"
    assert transcriber.last_load_seconds is not None and transcriber.last_load_seconds >= 0
    assert Transcriber().cpu_threads == 0   # 0 は faster-whisper の既定
