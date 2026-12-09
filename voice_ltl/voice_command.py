"""追尾のページの声の操作：ページが送る声の区間を文字にする（VoiceListener）。ROS も Whisper も要らない。

言葉から何をするか（止まって座る・立って追尾する）は voice_ltl.follow の voice_intent が決める。
ここでは、Whisper のモデルを待たせないことと、文字にするときの失敗を文にすることだけをする。

- モデルを読むのは warm_up か裏のスレッドだけで、hear はモデルを読まない（初回はダウンロードで数分かかる）。
  読み終わる前に届いた区間は、待たせずに MODEL_LOADING（読めなかったあとは HEAR_FAILED）の文を返す。
  待たせると、読み終わってから「止まって」や「来て」を実行し、その間にボタンでしたことを打ち消すため。
  読み終わっていないときに届いた区間は、まだ誰も読んでいなければ、裏で読み始める（読めなかったあとの読み直し）。
- 文字にするときの例外は、外に出さずに HEAR_FAILED の文にする（声の失敗は追尾に影響させない）。
- state（"loading"・"ready"・"failed"）で、モデルが使えるかをページに見せる（GET /api/voice/state）。
"""

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)

# 声の区間 1 つの上限 [byte]（256 KiB。16 kHz・16 bit・モノラルで約 8 s）。ページが送るのは最長 5 s
# （WAV で 160,044 byte）なので、その 1.6 倍ほど
MAX_VOICE_BYTES = 262_144
HEAR_FAILED = "聞き取れませんでした（音声認識を準備できません）"
MODEL_LOADING = "音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）"


class VoiceListener:
    """声の区間を transcriber で文字にする。同時には 1 つだけ文字にする。

    transcriber に load があれば、モデルを読む（warm_up か裏のスレッド）。読み終わるまで hear は
    文字にせず、すぐに MODEL_LOADING か HEAR_FAILED を返す。load の無い transcriber はすぐ使える。"""

    def __init__(self, transcriber: Callable[[bytes], str]):
        self._transcriber = transcriber
        self._lock = threading.Lock()        # 文字にするのは 1 つずつ
        self._state_lock = threading.Lock()  # _state を見る・変える
        load = getattr(transcriber, "load", None)
        self._load = load if callable(load) else None
        # idle（まだ誰も読んでいない）・loading・ready・failed
        self._state = "idle" if self._load is not None else "ready"

    @property
    def state(self) -> str:
        """モデルが使えるか："loading"（読み込み中か、まだ読んでいない）・"ready"・"failed"。"""
        with self._state_lock:
            return "loading" if self._state == "idle" else self._state

    def hear(self, audio: bytes) -> dict:
        """{"text": 文字}。文字にできなければ {"text": "", "error": 文}。
        モデルを読み終わる前は待たずに、読み込み中なら MODEL_LOADING、読めなかったなら
        HEAR_FAILED を返す。まだ誰も読んでいなければ（読めなかったあとも）、裏で読み始める。"""
        with self._state_lock:
            state = self._state
            if state in ("idle", "failed"):
                self._state = "loading"
        if state != "ready":
            if state in ("idle", "failed"):
                threading.Thread(target=self._load_model, name="whisper-load", daemon=True).start()
            return {"text": "", "error": HEAR_FAILED if state == "failed" else MODEL_LOADING}
        with self._lock:
            try:
                return {"text": self._transcriber(audio)}
            except Exception:
                # 意図: 文字起こしの例外は「聞き取れませんでした」の文にする。受け口は 200 で返し、
                # 追尾はそのまま続く。
                log.exception("声を文字にできません")
                return {"text": "", "error": HEAR_FAILED}

    def warm_up(self) -> None:
        """transcriber に load があれば、先に呼んでモデルを読んでおく（例外はログだけ）。
        ほかが読んでいる間は何もしない。"""
        if self._load is None:
            return
        with self._state_lock:
            if self._state == "loading":
                return
            self._state = "loading"
        self._load_model()

    def _load_model(self) -> None:
        try:
            took = self._load()
        except Exception:
            # 意図: モデルを読めない（初回にネットが無い等）ことは起動も追尾も止めない。
            # failed にして、次に届いた区間が裏で読み直す（それまでは HEAR_FAILED の文）。
            log.exception("音声認識のモデルを読み込めません")
            state = "failed"
        else:
            if isinstance(took, (int, float)):
                log.info("音声認識のモデルを読み込みました（%.1f 秒）", took)
            state = "ready"
        with self._state_lock:
            self._state = state
