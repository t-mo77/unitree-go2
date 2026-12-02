"""追尾のページの声の操作：文字になった言葉から「止まって」「来て」を決める。ROS も Whisper も要らない。

文はまず normalize でそろえる（NFKC、カタカナをひらがなへ、空白と句読点・記号を外し、末尾の
「ー」「っ」「〜」を落とす）。そのうえで decide が決める。

- 「止まって」はゆるめ：そろえた文のどこかに STOP_WORDS のどれかが入っていれば "stop"。
  「止まってる？」「一時停止」のように止まることについての文も止める（止める側に倒す）。
  ただし、STOP_WORDS を含むふだんの言葉（NOT_STOP：「まとめて」「まとまって」）は先に外して見る。
- 「来て」は厳しめ：そろえた文の全体が COME_UTTERANCES のどれかと同じときだけ "come"。
  周りの会話（「ちょっと来て」「これ着てみて」「来てる？」）で動き出さないため。
  「着て」「付いて来て」などは、Whisper が同じ音をそう書くことがあるので入れてある。
- 両方入っていたら止まる方（"stop" を先に見る）。どれでもなければ None。

VoiceListener は、ページが送る声の区切り（POST /api/voice）を 1 つずつ文字にして決める。
文字にできないとき（モデルが読めない・文字起こしの例外）は、例外を出さずに error の文を返す
（声の失敗は追尾に影響させない）。warm_up でモデルを先に読んでいる間（初回はダウンロードで
数分かかる）に届いた区切りは、待たせずに MODEL_LOADING の文を返す。待たせると、読み終わって
から「止まって」を実行し、その間にボタンで始めた追尾を止めてしまうため。
"""

import logging
import threading
import unicodedata
from typing import Callable

log = logging.getLogger(__name__)

# 声の区切り 1 つの上限 [byte]（256 KiB。16 kHz・16 bit・mono で約 8 s）。ページが送るのは最長 4 s
# （WAV で 128,044 byte）なので、その倍ほど
MAX_VOICE_BYTES = 262_144
HEAR_FAILED = "聞き取れませんでした（音声認識を準備できません）"
MODEL_LOADING = "音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）"

# normalize した後の形で書く（部分一致）
STOP_WORDS: tuple[str, ...] = ("止まって", "とまって", "止まれ", "とまれ", "すとっぷ", "止めて", "とめて", "停止")
# STOP_WORDS を含むが、止める言葉ではないふだんの言葉。normalize した後の形で書き、外してから STOP_WORDS を見る
NOT_STOP: tuple[str, ...] = ("まとめて", "まとまって")
# normalize した後の形で書く（完全一致）
COME_UTTERANCES: frozenset[str] = frozenset({
    "来て", "きて", "着て",
    "ついてきて", "ついて来て",
    "付いてきて", "付いて来て",
    "着いてきて", "着いて来て",
})

_KATAKANA_FIRST, _KATAKANA_LAST = 0x30A1, 0x30F6  # ァ〜ヶ
_KANA_OFFSET = 0x60                                 # カタカナ − ひらがな
_TRAILING = "ーっ〜"


def _to_hiragana(ch: str) -> str:
    code = ord(ch)
    if _KATAKANA_FIRST <= code <= _KATAKANA_LAST:
        return chr(code - _KANA_OFFSET)
    return ch


def normalize(text: str) -> str:
    """幅とかなをそろえ、空白・句読点・記号と、末尾の「ー」「っ」「〜」を外した文を返す。"""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(_to_hiragana(ch) for ch in t)
    t = "".join(ch for ch in t
                if not (ch.isspace() or unicodedata.category(ch)[0] in "PSZ"))
    return t.rstrip(_TRAILING)


def decide(text: str) -> str | None:
    """文字になった言葉から "stop"・"come"・None のどれかを返す。"""
    t = normalize(text)
    rest = t
    for word in NOT_STOP:
        rest = rest.replace(word, "")
    if any(word in rest for word in STOP_WORDS):
        return "stop"
    if t in COME_UTTERANCES:
        return "come"
    return None


class VoiceListener:
    """声の区切りを transcriber で文字にし、decide で決める。同時には 1 つだけ文字にする。"""

    def __init__(self, transcriber: Callable[[bytes], str]):
        self._transcriber = transcriber
        self._lock = threading.Lock()
        self._loading = threading.Event()   # warm_up がモデルを読んでいる間

    def hear(self, audio: bytes) -> dict:
        """{"text": 文字, "command": "stop"・"come"・None}。文字にできなければ "error" も付ける。
        warm_up がモデルを読んでいる間は、待たずに MODEL_LOADING を返す。"""
        if self._loading.is_set():
            return {"text": "", "command": None, "error": MODEL_LOADING}
        with self._lock:
            try:
                text = self._transcriber(audio)
            except Exception:
                # 意図: モデルが読めない（初回にネットが無い等）・文字起こしの例外は、どれも
                # 「聞き取れませんでした」の文にする。受け口は 200 で返し、追尾はそのまま続く。
                log.exception("声を文字にできません")
                return {"text": "", "command": None, "error": HEAR_FAILED}
        return {"text": text, "command": decide(text)}

    def warm_up(self) -> None:
        """transcriber に load があれば、先に呼んでモデルを読んでおく（例外はログだけ）。"""
        load = getattr(self._transcriber, "load", None)
        if not callable(load):
            return
        self._loading.set()
        try:
            with self._lock:
                try:
                    load()
                except Exception:
                    # 意図: 先読みの失敗は起動を止めない。最初の hear がもう一度読みにいき、
                    # 読めなければ HEAR_FAILED の文になる。
                    log.exception("音声認識のモデルを先に読めませんでした")
        finally:
            self._loading.clear()
