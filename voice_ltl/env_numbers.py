"""env.txt の数の設定を読む（見守りと追従の見守りで共用）。"""
import math
from typing import Callable, Mapping


def env_number(env: Mapping[str, str], name: str, default: float, ok: Callable[[float], bool],
               rule: str) -> float:
    """空なら default。数でない・ok に合わないなら ValueError（変数名と今の値を含む日本語の文）。"""
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not ok(value):
        raise ValueError(f"{name} は{rule}にしてください（今: {raw!r}）")
    return value


def positive_seconds(value: float) -> bool:
    return 0.0 < value < math.inf     # nan も外れる


def ratio(value: float) -> bool:
    return 0.0 <= value <= 1.0
