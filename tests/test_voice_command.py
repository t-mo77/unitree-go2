"""声の区間を文字にする VoiceListener（voice_ltl/voice_command.py）。モデルの読み込みと state。

Whisper のモデルは読み込まない：transcriber は文を返すだけの関数か、load を持つ偽物。
受け口（POST /api/voice）は tests/test_follow_voice.py、言葉の決め方は tests/test_follow.py（voice_intent）。
"""

import logging
import threading
import time
from unittest.mock import Mock

from voice_ltl.voice_command import HEAR_FAILED, MODEL_LOADING, VoiceListener

AUDIO = b"RIFF....WAVE"  # 中身は見ない（transcriber が偽物）


def test_hear_gives_the_text():
    assert VoiceListener(lambda audio: "来て").hear(AUDIO) == {"text": "来て"}


def test_transcriber_error_is_a_message(caplog):
    def broken(audio):
        raise OSError("文字にできません")

    assert VoiceListener(broken).hear(AUDIO) == {"text": "", "error": HEAR_FAILED}
    assert "文字にできません" in caplog.text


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
    assert results == [{"text": "来て"}] * 4


def test_warm_up_loads_once_and_keeps_errors_in_the_log(caplog):
    caplog.set_level(logging.INFO, logger="voice_ltl.voice_command")
    transcriber = Mock(return_value="来て")
    transcriber.load.return_value = 1.5             # Transcriber.load は読んだ秒数を返す
    listener = VoiceListener(transcriber)
    listener.warm_up()
    transcriber.load.assert_called_once_with()
    assert "読み込みました（1.5 秒）" in caplog.text
    transcriber.load.side_effect = OSError("ネットがありません")
    listener.warm_up()                               # 例外は外に出さない
    assert "ネットがありません" in caplog.text
    VoiceListener(lambda audio: "").warm_up()        # load の無い transcriber は何もしない


def test_voice_heard_while_the_model_loads_is_answered_at_once():
    """先読み（warm_up）でモデルを読んでいる間（初回はダウンロードで数分）に届いた声は、待たせずに
    読み込み中の文を返す。待たせると、読み終わってから「止まって」や「来て」を実行し、その間に
    ボタンでしたことを打ち消してしまう。"""
    loading = threading.Event()
    release = threading.Event()
    heard = []

    class SlowToLoad:
        def load(self):
            loading.set()
            release.wait(5)

        def __call__(self, audio):
            heard.append(audio)
            return "止まって"

    listener = VoiceListener(SlowToLoad())
    warm = threading.Thread(target=listener.warm_up)
    warm.start()
    try:
        assert loading.wait(5)
        assert listener.hear(AUDIO) == {"text": "", "error": MODEL_LOADING}
        assert "読み込んでいます" in MODEL_LOADING
        assert heard == []
    finally:
        release.set()
        warm.join(5)
    assert listener.hear(AUDIO) == {"text": "止まって"}   # 読み終わったら聞く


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
    すぐに文を返し、読み直しは裏でする（次の区間が読み直しのきっかけ）。"""
    model = FlakyModel()
    listener = VoiceListener(model)
    listener.warm_up()                                  # 失敗（ログだけ）
    assert "ネットがありません" in caplog.text
    try:
        assert _hear_within(listener, 1) == {"text": "", "error": HEAR_FAILED}
        assert model.downloading.wait(5)                # 読み直しは裏で
        assert _hear_within(listener, 1) == {"text": "", "error": MODEL_LOADING}   # 読み直している間も待たない
        assert model.loads == 2                         # 読み直しは 1 つだけ
    finally:
        model.release.set()
    assert _until(lambda: listener.hear(AUDIO) == {"text": "止まって"})   # 読み終わったら聞く
    assert model.loads == 2


def test_voice_before_any_warm_up_starts_the_load_and_does_not_wait():
    model = FlakyModel(fail_first=False)
    listener = VoiceListener(model)
    try:
        assert _hear_within(listener, 1) == {"text": "", "error": MODEL_LOADING}
        assert model.downloading.wait(5)
        listener.warm_up()                              # 読んでいる間は、もう 1 つ読まない
        assert model.loads == 1
    finally:
        model.release.set()
    assert _until(lambda: listener.hear(AUDIO) == {"text": "止まって"})
    assert model.loads == 1


def test_listener_state_follows_the_model_load():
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
