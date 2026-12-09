"""追尾のページの声の操作の受け口（POST /api/voice・GET /api/voice/state）と、main() での声の操作の
作り方（FOLLOW_VOICE・WHISPER_MODEL・WHISPER_THREADS、作れないときは声なし）・Transcriber.load。
ページの JS の渡し方（no-cache・follow_voice.js を先に読む）も確かめる。

言葉の決め方（voice_intent）と、止めて座る・立つの基本は tests/test_follow.py、VoiceListener は
tests/test_voice_command.py、ページの JS は tests/js（node）。

Whisper のモデルは読み込まない：transcriber は文を返すだけの関数で、Transcriber.load は偽の
WhisperModel で確かめる。main() の確かめでは、Transcriber を偽物に差し替える（voice_listener は
faster-whisper と ctranslate2 を読めるかだけ確かめる。無いときは sys.modules で隠す）。
"""

import asyncio
import sys
import threading
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from go2_nl_control.actions import STANDING
from voice_ltl import follow, stt
from voice_ltl.stt import Transcriber
from voice_ltl.voice_command import HEAR_FAILED, MAX_VOICE_BYTES, MODEL_LOADING, VoiceListener

PAGE = "http://localhost:8810"
AUDIO = b"RIFF....WAVE"  # 中身は見ない（transcriber が偽物）


def _track():
    track = Mock()
    track.owner = None
    track.stop_epoch = 0
    track.sit.return_value = "Go2 が座りました"
    track.stand.return_value = "Go2 が立ちました"
    return track


def _client(track, voice, fall=None):
    app = follow.create_follow_app(track, 8810, Mock(), transcribe=voice, fall=fall)
    return TestClient(app, base_url=PAGE, headers={"Origin": PAGE})


def _post(client, body=AUDIO, path="/api/voice"):
    return client.post(path, content=body, headers={"Content-Type": "audio/wav"})


class SlowModel:
    """load を持つ transcriber。release まで読み終わらない（ダウンロード）。"""

    def __init__(self, text="止まって", fail=False):
        self.text = text
        self.fail = fail
        self.release = threading.Event()

    def load(self):
        self.release.wait(5)
        if self.fail:
            raise OSError("ネットがありません")

    def __call__(self, audio):
        return self.text


def test_voice_disabled_is_503_and_has_no_state():
    client = _client(_track(), None)
    response = _post(client)
    assert response.status_code == 503
    assert response.json() == {"message": "音声認識が使えません"}
    assert client.get("/api/voice/state").status_code == 404
    assert client.get("/api/config").json()["voice"] is False


def test_a_listener_is_used_as_is_and_a_function_is_wrapped():
    listener = VoiceListener(lambda audio: "こんにちは")
    for voice in (listener, lambda audio: "こんにちは"):
        client = _client(_track(), voice)
        assert client.get("/api/config").json()["voice"] is True
        assert client.get("/api/voice/state").json() == {"state": "ready"}
        assert _post(client).json()["text"] == "こんにちは"


def test_transcriber_error_is_a_200_message_and_does_nothing(caplog):
    def broken(audio):
        raise OSError("文字にできません")

    track = _track()
    response = _post(_client(track, broken))
    assert response.status_code == 200
    assert response.json() == {"text": "", "intent": None, "message": HEAR_FAILED, "model": "ready"}
    assert "文字にできません" in caplog.text
    track.stop.assert_not_called()
    track.sit.assert_not_called()
    track.stand.assert_not_called()


def test_unexpected_stop_failure_is_reported_as_unconfirmed_not_500(caplog):
    # /api/voice は 500 を返さない。止めるときに思わぬ例外が出ても、停止を確かめられない文にする
    # （純正リモコンで非常停止）。座らせない
    track = _track()
    track.stop.side_effect = ValueError("思わぬ例外")
    response = _post(_client(track, lambda audio: "止まって"))
    assert response.status_code == 409
    assert response.json() == {"text": "止まって", "intent": "stop", "message": follow.STOP_UNCONFIRMED}
    track.stop.assert_called_once_with(confirm=True)
    track.sit.assert_not_called()
    assert "思わぬ例外" in caplog.text


def test_voice_heard_while_the_model_loads_is_answered_at_once_and_does_nothing():
    """モデルを読んでいる間（初回はダウンロードで数分）に届いた声は、待たせずに読み込み中の文を返す。
    待たせると、読み終わってから「止まって」を実行し、その間にボタンで始めた追尾を止めてしまう。"""
    model = SlowModel()
    listener = VoiceListener(model)
    warm = threading.Thread(target=listener.warm_up)
    warm.start()
    track = _track()
    client = _client(track, listener)
    try:
        assert client.get("/api/voice/state").json() == {"state": "loading"}
        response = _post(client)
        assert response.status_code == 200
        assert response.json() == {"text": "", "intent": None, "message": MODEL_LOADING, "model": "loading"}
        track.stop.assert_not_called()
        track.sit.assert_not_called()
    finally:
        model.release.set()
        warm.join(5)
    assert client.get("/api/voice/state").json() == {"state": "ready"}
    assert _post(client).json()["intent"] == "stop"   # 読み終わったら聞く
    track.stop.assert_called_once_with(confirm=True)


def test_voice_after_a_failed_load_says_so_and_loads_again_in_the_background():
    model = SlowModel(fail=True)
    model.release.set()
    listener = VoiceListener(model)
    listener.warm_up()
    track = _track()
    client = _client(track, listener)
    assert client.get("/api/voice/state").json() == {"state": "failed"}
    model.fail = False                     # 次は読める（ダウンロードに時間がかかる）
    model.release.clear()
    try:
        # 読めなかったことを伝え、裏で読み直し始める（読み直している間は loading）
        assert _post(client).json() == {"text": "", "intent": None, "message": HEAR_FAILED, "model": "loading"}
        track.stop.assert_not_called()
    finally:
        model.release.set()


def test_voice_while_the_fall_check_listens_but_the_model_cannot_hear_is_not_a_reply():
    fall = Mock()
    fall.listening.return_value = True
    model = SlowModel()
    listener = VoiceListener(model)        # まだ読んでいない
    try:
        result = _post(_client(_track(), listener, fall=fall)).json()
        assert result["message"] == MODEL_LOADING and result["intent"] is None
        fall.hear.assert_not_called()      # 聞き取れなかった声を、返事にしない
    finally:
        model.release.set()


def test_voice_state_says_whether_the_model_can_be_used():
    model = SlowModel()
    listener = VoiceListener(model)
    client = _client(_track(), listener)
    response = client.get("/api/voice/state")
    assert response.status_code == 200
    assert response.json() == {"state": "loading"}
    assert response.headers["cache-control"] == "no-store"
    model.release.set()
    listener.warm_up()
    assert client.get("/api/voice/state").json() == {"state": "ready"}

    broken = SlowModel(fail=True)
    broken.release.set()
    failed = VoiceListener(broken)
    failed.warm_up()
    assert _client(_track(), failed).get("/api/voice/state").json() == {"state": "failed"}


def test_voice_state_is_for_the_page_only():
    client = _client(_track(), lambda audio: "")
    assert client.get("/api/voice/state", headers={"host": "evil.example:8810"}).status_code == 403
    assert client.get("/api/voice/state", headers={"host": "localhost:9999"}).status_code == 403


def test_too_large_is_413():
    # ページが送るのは最長 5 s（16 kHz・16 bit・モノラルの WAV で 160,044 byte）。上限は 256 KiB
    longest_page_wav = 44 + 5 * 16000 * 2
    assert MAX_VOICE_BYTES == 262_144 and MAX_VOICE_BYTES > longest_page_wav
    heard = []
    track = _track()
    client = _client(track, lambda audio: heard.append(audio) or "")
    response = _post(client, b"\0" * (MAX_VOICE_BYTES + 1))
    assert response.status_code == 413
    assert response.json() == {"message": "音声が長すぎます（256 KiB まで）"}
    assert heard == []
    track.stop.assert_not_called()
    assert _post(client, b"\0" * MAX_VOICE_BYTES).status_code == 200   # ちょうど上限は受ける
    assert _post(client, b"\0" * longest_page_wav).status_code == 200


def test_too_large_is_413_while_streaming():
    # 上限を越えた塊で読むのをやめる（全部を読んでから断らない）。TestClient は体を先に全部
    # 読むので、ASGI のアプリを直に呼ぶ
    app = follow.create_follow_app(_track(), 8810, Mock(), transcribe=lambda audio: "")
    scope = {"type": "http", "method": "POST", "path": "/api/voice", "raw_path": b"/api/voice",
             "query_string": b"", "root_path": "", "scheme": "http", "http_version": "1.1",
             "server": ("localhost", 8810), "client": ("127.0.0.1", 50000),
             "headers": [(b"host", b"localhost:8810"), (b"origin", PAGE.encode()),
                         (b"content-type", b"audio/wav")]}
    chunk, chunks = 65_536, 100
    received, sent = 0, []

    async def receive():
        nonlocal received
        if received >= chunks:
            return {"type": "http.disconnect"}
        received += 1
        return {"type": "http.request", "body": b"\0" * chunk, "more_body": received < chunks}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 413
    assert received == MAX_VOICE_BYTES // chunk + 1      # 上限を越えた 5 つ目の塊まで


def test_other_origin_is_403():
    track = _track()
    heard = []
    client = _client(track, lambda audio: heard.append(audio) or "止まって")
    no_origin = TestClient(client.app, base_url=PAGE)
    assert _post(no_origin).status_code == 403
    assert client.post("/api/voice", content=AUDIO,
                       headers={"Origin": "https://evil.example"}).status_code == 403
    assert heard == []
    track.stop.assert_not_called()


def test_everyday_words_that_contain_a_stop_word_do_not_stop():
    # 「まとまって」は「とまって」「まって」を含むが、止める言葉ではない
    track = _track()
    response = _post(_client(track, lambda audio: "意見がまとまって"))
    assert response.status_code == 200 and response.json()["intent"] is None
    track.stop.assert_not_called()
    track.sit.assert_not_called()


def test_come_after_a_stop_does_not_stand():
    """「来て」の区間を録り始めてから止める操作（「止まる」・「止まって」）があったら、立たせない
    （伏せさせたのに、あとから届いた「来て」で立ち上がらないように）。"""
    # ページが知らせる：区間を送る前に止めた
    track = _track()
    client = _client(track, lambda audio: "来て")
    response = _post(client, path="/api/voice?after_stop=1")
    assert response.status_code == 409
    assert response.json() == {"text": "来て", "intent": "come", "message": follow.STOPPED}
    track.stand.assert_not_called()

    # ここで受けてから止めた：受けたときの stop_epoch を stand に渡す（WalkToUwb.stand が断る）
    track = _track()
    track.stop_epoch = 3

    def transcribe(audio):
        track.stop_epoch = 4                  # 書き起こしの間に「止まる」を押した
        return "来て"

    assert _post(_client(track, transcribe)).status_code == 200
    track.stand.assert_called_once_with(3)


def test_stand_refuses_after_a_stop():
    link = Mock()
    link.posture.return_value = STANDING
    link.error_code.return_value = follow.CLASSIC
    walker = follow.WalkToUwb(link, Mock())
    epoch = walker.stop_epoch
    assert walker.stand(epoch) == "Go2 は立っています"
    walker.stop(confirm=False)                   # 「止まる」・「止まって」
    with pytest.raises(RuntimeError, match=follow.STOPPED):
        walker.stand(epoch)
    assert walker.stand(walker.stop_epoch) == "Go2 は立っています"
    assert walker.stand() == "Go2 は立っています"   # 画面のボタン（/api/stand）は前のままに立つ


@pytest.mark.parametrize("name", ["follow_voice.js", "follow.js", "voice-worklet.js", "style.css"])
def test_the_page_files_are_checked_with_the_pc_each_time(name):
    # follow.html は no-store（いつも新しい）。JS と CSS も、ブラウザが古い写しを確かめずに使わないようにする
    # （no-cache）。古い follow_voice.js を新しい follow.js と使うと、部品が食い違う
    client = _client(_track(), None)
    response = client.get(f"/static/{name}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_the_page_reads_follow_voice_js_before_follow_js():
    page = _client(_track(), None).get("/").text
    assert page.index("/static/follow_voice.js") < page.index("/static/follow.js")
    assert not (follow.STATIC / "follow_voice_worklet.js").exists()   # 聞き取りは voice-worklet.js


def test_transcriber_load_passes_the_threads_and_is_idempotent(monkeypatch):
    faster_whisper = pytest.importorskip("faster_whisper")
    made = []

    class FakeModel:
        def __init__(self, *args, **kwargs):
            made.append((args, kwargs))

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    transcriber = Transcriber("tiny", cpu_threads=2)
    assert transcriber.load() >= 0
    first = transcriber._model
    transcriber.load()
    assert len(made) == 1 and transcriber._model is first
    args, kwargs = made[0]
    assert args == ("tiny",)
    assert kwargs["cpu_threads"] == 2 and kwargs["compute_type"] == "int8"
    assert Transcriber().cpu_threads == 0   # 0 は faster-whisper の既定


@pytest.mark.parametrize("value", ["0", "false", "OFF", " no "])
def test_follow_voice_off_makes_no_transcriber(monkeypatch, value):
    made = Mock(side_effect=AssertionError("声の操作を切ったら Transcriber を作らない"))
    monkeypatch.setattr(stt, "Transcriber", made)
    assert follow.voice_listener({"FOLLOW_VOICE": value}) is None
    made.assert_not_called()


def test_voice_listener_passes_the_whisper_settings(monkeypatch, caplog):
    made = Mock()
    monkeypatch.setattr(stt, "Transcriber", made)
    assert isinstance(follow.voice_listener({}), VoiceListener)
    made.assert_called_once_with("small", cpu_threads=2)          # 既定
    made.reset_mock()
    env = {"FOLLOW_VOICE": "1", "WHISPER_MODEL": " base ", "WHISPER_THREADS": "4"}
    assert isinstance(follow.voice_listener(env), VoiceListener)
    made.assert_called_once_with("base", cpu_threads=4)
    assert caplog.text == ""


@pytest.mark.parametrize("value", ["2.5", "two", "-1", "0"])
def test_bad_whisper_threads_is_logged_and_does_not_stop_the_page(monkeypatch, caplog, value):
    # 声は足すもの：声の設定の誤りで追尾のページを止めない。ログに出して既定の 2 で動かす
    made = Mock()
    monkeypatch.setattr(stt, "Transcriber", made)
    assert isinstance(follow.voice_listener({"WHISPER_THREADS": value}), VoiceListener)
    made.assert_called_once_with("small", cpu_threads=2)
    assert "WHISPER_THREADS は 1 以上の整数にしてください" in caplog.text and repr(value) in caplog.text


def test_unknown_follow_voice_is_logged_and_keeps_voice_on(monkeypatch, caplog):
    monkeypatch.setattr(stt, "Transcriber", Mock())
    assert isinstance(follow.voice_listener({"FOLLOW_VOICE": "nein"}), VoiceListener)
    assert "FOLLOW_VOICE" in caplog.text and "'nein'" in caplog.text


def test_voice_that_cannot_be_imported_leaves_the_page_without_voice(monkeypatch, caplog):
    # av や faster-whisper が無い・壊れているときも、追尾のページは声なしで動かす（声は足すもの）
    monkeypatch.setitem(sys.modules, "voice_ltl.stt", None)
    assert follow.voice_listener({}) is None
    assert "声の操作を使わずに追尾のページを動かします" in caplog.text


@pytest.mark.parametrize("package", ["faster_whisper", "ctranslate2"])
def test_voice_without_the_whisper_packages_leaves_the_page_without_voice(monkeypatch, caplog, package):
    # stt は faster-whisper（と ctranslate2）をモデルを読むとき（load）にだけ読むので、voice_listener が
    # 起動のときに確かめる。無ければ声なしで動かす（モデルの読み込みで失敗して「使えません」にしない）
    monkeypatch.setattr(stt, "Transcriber", Mock())
    monkeypatch.setitem(sys.modules, package, None)
    assert follow.voice_listener({}) is None
    assert "声の操作を使わずに追尾のページを動かします" in caplog.text
    assert package in caplog.text


def test_voice_that_cannot_be_built_leaves_the_page_without_voice(monkeypatch, caplog):
    monkeypatch.setattr(stt, "Transcriber", Mock(side_effect=OSError("モデルの置き場所を作れません")))
    assert follow.voice_listener({}) is None
    assert "声の操作を使わずに追尾のページを動かします" in caplog.text
    assert "モデルの置き場所を作れません" in caplog.text


def _quiet_main(monkeypatch):
    """main() の ROS・カメラ・倒れの確かめ・見守りを偽物にする。(create_follow_app, uvicorn.run) の Mock。"""
    monkeypatch.setattr(follow, "RosLink", Mock(return_value=Mock()))
    for name in ("FollowPositions", "SpinningLink", "WalkToUwb", "VideoHubCamera", "start_watch"):
        monkeypatch.setattr(follow, name, Mock(return_value=None if name == "start_watch" else Mock()))
    monkeypatch.setattr(follow, "start_fall_check", Mock(return_value=(None, threading.Event())))
    make_app, serve = Mock(), Mock()
    monkeypatch.setattr(follow, "create_follow_app", make_app)
    monkeypatch.setattr(follow.uvicorn, "run", serve)
    monkeypatch.setenv("SIM", "0")
    monkeypatch.setenv("FALL_CHECK", "0")
    monkeypatch.delenv("FOLLOW_VOICE", raising=False)
    return make_app, serve


@pytest.mark.parametrize("module", ["voice_ltl.stt", "faster_whisper"])
def test_main_runs_the_page_without_voice_when_voice_cannot_be_imported(monkeypatch, module):
    make_app, serve = _quiet_main(monkeypatch)
    monkeypatch.setitem(sys.modules, module, None)
    follow.main()                          # 落ちずにページを出す
    serve.assert_called_once()
    assert make_app.call_args.args[5] is None   # 声なし（/api/config の voice は false）


def test_main_reads_the_model_in_the_background_unless_voice_is_off(monkeypatch):
    made, loaded = [], threading.Event()

    class FakeTranscriber:
        def __init__(self, model_size, cpu_threads):
            made.append((model_size, cpu_threads))

        def load(self):
            loaded.set()

        def __call__(self, audio):
            return ""

    make_app, serve = _quiet_main(monkeypatch)
    monkeypatch.setattr(stt, "Transcriber", FakeTranscriber)
    monkeypatch.setenv("WHISPER_MODEL", "base")
    monkeypatch.setenv("WHISPER_THREADS", "3")
    follow.main()
    assert made == [("base", 3)]
    assert loaded.wait(5)                  # 先読みは裏のスレッドで（VoiceListener.warm_up）
    voice = make_app.call_args.args[5]
    assert isinstance(voice, VoiceListener)
    deadline = time.monotonic() + 5
    while voice.state != "ready" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert voice.state == "ready"

    made.clear()
    loaded.clear()
    monkeypatch.setenv("FOLLOW_VOICE", "0")
    follow.main()
    assert made == []
    assert not loaded.wait(0.2)
    assert make_app.call_args.args[5] is None
