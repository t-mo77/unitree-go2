"""追尾のページの声の操作の受け口（POST /api/voice・GET /api/voice/state）と、その中の VoiceListener
（モデルの読み込みと state）・Transcriber.load、main() での声の操作の作り方（FOLLOW_VOICE・
WHISPER_MODEL・WHISPER_THREADS、作れないときは声なし）。ページの JS の渡し方（no-cache）と、ページと
同じ答えの文も確かめる。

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

from voice_ltl import follow, stt
from voice_ltl.stt import Transcriber
from voice_ltl.voice_command import HEAR_FAILED, MAX_VOICE_BYTES, MODEL_LOADING, VoiceListener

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


def test_unexpected_stop_failure_is_reported_as_unconfirmed_not_500(caplog):
    # /api/voice は 500 を返さない。停止で思わぬ例外が出ても、停止を確かめられない文にする
    track = Mock()
    track.stop.side_effect = ValueError("思わぬ例外")
    response = _post(_client(track, _hearing("止まって")))
    assert response.status_code == 200
    assert response.json() == {"text": "止まって", "command": "stop", "message": follow.STOP_UNCONFIRMED}
    track.stop.assert_called_once_with(confirm=True)
    assert "思わぬ例外" in caplog.text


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
    # ページが送るのは最長 4 s（16 kHz・16 bit・mono の WAV で 128,044 byte）。上限は 256 KiB
    longest_page_wav = 44 + 4 * 16000 * 2
    assert MAX_VOICE_BYTES == 262_144 and MAX_VOICE_BYTES >= 2 * longest_page_wav - 44
    heard = []
    voice = VoiceListener(lambda audio: heard.append(audio) or "")
    track = Mock()
    client = _client(track, voice)
    response = _post(client, b"\0" * 262_145)
    assert response.status_code == 413
    assert response.json() == {"message": "音声が長すぎます"}
    assert heard == []
    track.stop.assert_not_called()
    assert _post(client, b"\0" * 262_144).status_code == 200   # ちょうど上限は受ける
    assert _post(client, b"\0" * longest_page_wav).status_code == 200


def test_too_large_is_413_while_streaming():
    # 上限を越えた塊で読むのをやめる（全部を読んでから断らない）。TestClient は体を先に全部
    # 読むので、ASGI のアプリを直に呼ぶ
    app = follow.create_follow_app(Mock(), 8810, Mock(), voice=VoiceListener(lambda audio: ""))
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
    assert received == 262_144 // chunk + 1      # 上限を越えた 5 つ目の塊まで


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


class FlakyModel:
    """Transcriber の代わり。1 回目の load は失敗し（初回にネットが無い）、2 回目からは release まで
    止まる（ダウンロード）。Transcriber と同じく、文字にするときも読んでいなければ読む。"""

    def __init__(self, fail_first=True):
        self.loads = 0
        self.loaded = False
        self.fail_first = fail_first
        self.downloading = threading.Event()
        self.release = threading.Event()

    def load(self):
        if self.loaded:
            return
        self.loads += 1
        if self.fail_first and self.loads == 1:
            raise OSError("ネットがありません")
        self.downloading.set()
        self.release.wait(10)
        self.loaded = True

    def __call__(self, audio):
        self.load()
        return "止まって"


def _hear_within(listener, seconds):
    """listener.hear を別のスレッドで呼び、seconds 以内に返った答え（返らなければ None）。"""
    answers = []
    thread = threading.Thread(target=lambda: answers.append(listener.hear(AUDIO)), daemon=True)
    thread.start()
    thread.join(seconds)
    return answers[0] if answers else None


def _until(check, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_voice_after_a_failed_warm_up_does_not_wait_for_the_download(caplog):
    """先読みが失敗したあとの声は、モデルを読み直す（初回はダウンロードで数分）のを待たない。
    待たせると、読み終わってから「止まって」を実行し、その間にボタンで始めた追尾を止めてしまう。
    すぐに文を返し、読み直しは裏でする。"""
    model = FlakyModel()
    listener = VoiceListener(model)
    listener.warm_up()                                  # 失敗（ログだけ）
    assert "ネットがありません" in caplog.text
    try:
        first = _hear_within(listener, 1)
        assert first == {"text": "", "command": None, "error": HEAR_FAILED}
        assert model.downloading.wait(5)                # 読み直しは裏で
        again = _hear_within(listener, 1)               # 読み直している間も待たない
        assert again == {"text": "", "command": None, "error": MODEL_LOADING}
        assert model.loads == 2                         # 読み直しは 1 つだけ
    finally:
        model.release.set()
    assert _until(lambda: listener.hear(AUDIO)["command"] == "stop")   # 読み終わったら聞く
    assert model.loads == 2


def test_voice_before_any_warm_up_starts_the_load_and_does_not_wait():
    model = FlakyModel(fail_first=False)
    listener = VoiceListener(model)
    try:
        assert _hear_within(listener, 1) == {"text": "", "command": None, "error": MODEL_LOADING}
        assert model.downloading.wait(5)
        listener.warm_up()                              # 読んでいる間は、もう 1 つ読まない
        assert model.loads == 1
    finally:
        model.release.set()
    assert _until(lambda: listener.hear(AUDIO)["command"] == "stop")
    assert model.loads == 1


def test_listener_state_follows_the_model_load(caplog):
    assert VoiceListener(lambda audio: "").state == "ready"   # load の無い transcriber はすぐ使える
    model = FlakyModel()
    listener = VoiceListener(model)
    assert listener.state == "loading"                         # まだ読んでいない（起動で読み始める）
    listener.warm_up()
    assert listener.state == "failed"
    try:
        listener.hear(AUDIO)                                   # 裏で読み直し始める
        assert listener.state == "loading"
    finally:
        model.release.set()
    assert _until(lambda: listener.state == "ready")


def test_voice_state_says_whether_the_model_can_be_used():
    model = FlakyModel(fail_first=False)
    listener = VoiceListener(model)
    client = _client(Mock(), listener)
    response = client.get("/api/voice/state")
    assert response.status_code == 200
    assert response.json() == {"state": "loading"}
    assert response.headers["cache-control"] == "no-store"
    model.release.set()
    listener.warm_up()
    assert client.get("/api/voice/state").json() == {"state": "ready"}

    broken = VoiceListener(FlakyModel())
    broken.warm_up()
    assert _client(Mock(), broken).get("/api/voice/state").json() == {"state": "failed"}

    off = _client(Mock(), None).get("/api/voice/state")
    assert off.status_code == 503
    assert off.json() == {"message": "声の操作は使えません"}


def test_the_page_knows_the_answers_that_say_the_model_cannot_be_used():
    # ページ（follow_voice.js の sendVoice）は、/api/voice の答えの error がこの文のとき、声の欄を
    # 読み込み中・使えないに戻す（PC を起動し直したときなど）。文を変えるときは、両方を変える
    page = (follow.STATIC / "follow_voice.js").read_text(encoding="utf-8")
    assert f'["{MODEL_LOADING}", "loading"]' in page
    assert f'["{HEAR_FAILED}", "failed"]' in page


@pytest.mark.parametrize("name", ["follow_voice.js", "follow.js", "follow_voice_worklet.js", "style.css"])
def test_the_page_files_are_checked_with_the_pc_each_time(name):
    # follow.html は no-store（いつも新しい）。JS と CSS も、ブラウザが古い写し（キャッシュ）を確かめずに
    # 使わないようにする（no-cache）。古い follow_voice.js を新しい follow.js と使うと、部品が食い違う
    client = _client(Mock(), None)
    response = client.get(f"/static/{name}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    again = client.get(f"/static/{name}", headers={"If-None-Match": response.headers["etag"]})
    assert again.status_code == 304        # 変わっていなければ、中身は送らない
    assert again.headers["cache-control"] == "no-cache"


def test_voice_state_is_for_the_page_only():
    client = _client(Mock(), _hearing(""))
    assert client.get("/api/voice/state", headers={"host": "evil.example:8810"}).status_code == 403
    assert client.get("/api/voice/state", headers={"host": "localhost:9999"}).status_code == 403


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
    made = Mock()
    monkeypatch.setattr(stt, "Transcriber", made)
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


@pytest.mark.parametrize("module", ["voice_ltl.stt", "faster_whisper"])
def test_main_runs_the_page_without_voice_when_voice_cannot_be_imported(monkeypatch, module):
    monkeypatch.setitem(sys.modules, module, None)
    monkeypatch.setattr(follow, "RosLink", Mock(return_value=Mock()))
    for name in ("FollowPositions", "SpinningLink", "WalkToUwb", "VideoHubCamera"):
        monkeypatch.setattr(follow, name, Mock())
    make_app = Mock()
    monkeypatch.setattr(follow, "create_follow_app", make_app)
    serve = Mock()
    monkeypatch.setattr(follow.uvicorn, "run", serve)
    monkeypatch.setenv("SIM", "0")
    monkeypatch.delenv("FOLLOW_VOICE", raising=False)
    follow.main()                          # 落ちずにページを出す
    serve.assert_called_once()
    assert make_app.call_args.args[5] is None   # voice なし（/api/config の voice は false）


def test_main_reads_the_model_in_the_background_unless_voice_is_off(monkeypatch):
    made, loaded = [], threading.Event()

    class FakeTranscriber:
        def __init__(self, model_size, cpu_threads):
            made.append((model_size, cpu_threads))

        def load(self):
            loaded.set()

        def __call__(self, audio):
            return ""

    monkeypatch.setattr(stt, "Transcriber", FakeTranscriber)
    link = Mock()
    link.prepare_onboard_avoidance.side_effect = RuntimeError("ここで止める")
    monkeypatch.setattr(follow, "RosLink", Mock(return_value=link))
    monkeypatch.setattr(follow.uvicorn, "run", Mock())
    monkeypatch.setenv("SIM", "0")
    monkeypatch.setenv("WHISPER_MODEL", "base")
    monkeypatch.setenv("WHISPER_THREADS", "3")
    monkeypatch.delenv("FOLLOW_VOICE", raising=False)
    with pytest.raises(SystemExit, match="ここで止める"):
        follow.main()
    assert made == [("base", 3)]
    assert loaded.wait(5)                  # 先読みは裏のスレッドで

    made.clear()
    loaded.clear()
    monkeypatch.setenv("FOLLOW_VOICE", "0")
    with pytest.raises(SystemExit, match="ここで止める"):
        follow.main()
    assert made == []
    assert not loaded.wait(0.2)
