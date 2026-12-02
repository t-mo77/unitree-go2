"""追尾のページの声の操作：文字になった言葉から「止まって」「来て」を決める。ROS も Whisper も要らない。

文はまず normalize でそろえる（NFKC、カタカナをひらがなへ、空白と句読点・記号を外し、末尾の
「ー」「っ」「〜」を落とす）。そのうえで decide が決める。

- 「止まって」はゆるめ：そろえた文のどこかに STOP_WORDS のどれかが入っていれば "stop"。
- 「来て」は厳しめ：そろえた文の全体が COME_UTTERANCES のどれかと同じときだけ "come"。
  周りの会話（「ちょっと来て」「これ着てみて」「来てる？」）で動き出さないため。
  「着て」「付いて来て」などは、Whisper が同じ音をそう書くことがあるので入れてある。
- 両方入っていたら止まる方（"stop" を先に見る）。どれでもなければ None。
"""

import unicodedata

# normalize した後の形で書く（部分一致）
STOP_WORDS: tuple[str, ...] = ("止まって", "とまって", "止まれ", "とまれ", "すとっぷ", "止めて", "とめて", "停止")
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
    if any(word in t for word in STOP_WORDS):
        return "stop"
    if t in COME_UTTERANCES:
        return "come"
    return None
