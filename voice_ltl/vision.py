"""見守りの目：写真を 1 枚ずつ、画像を読める AI に送って「床に倒れている人がいるか」を聞く。

家の中の写真を OpenRouter（とその先の AI の会社）に送ることになる。ログには画像の base64 も
API キーも出さない（相手の返事にそれが混じっていても伏せる）。
"""
import base64
import logging
from dataclasses import dataclass
from typing import Callable, Mapping

from voice_ltl.openrouter import (MSG_BAD_KEY, MSG_UNREADABLE, OPENROUTER_URL, OpenRouterError, ask_json,
                                  post_http)

log = logging.getLogger(__name__)

DEFAULT_MODEL = "google/gemini-3-flash-preview"
FAKE_LABEL = "偽物（画像の名前で判断）"
DESCRIPTION_MAX = 200

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "person_visible": {"type": "boolean"},
        "fallen_likelihood": {"type": "number"},
        "description": {"type": "string"},
    },
    "required": ["person_visible", "fallen_likelihood", "description"],
    "additionalProperties": False,
}

PROMPT = """あなたは、高齢者を家や外出先で見守るロボット犬の目です。
写真は、床や地面から 30 cm ほどの高さにあるロボットの前のカメラで撮ったものです。
写っている人が「床や地面に倒れていて、自分で起き上がれなさそうか」を判断してください。

次の JSON だけを返してください。
- person_visible：人が写っていれば true、いなければ false。
- fallen_likelihood：床に倒れている見込み（0 から 1）。答えへの自信ではなく、倒れている見込みの高さ。
  - 床や地面に横たわって動けなさそう、うつ伏せ・横向きで伸びている、家具や壁のそばで崩れ落ちている：高く（0.7 以上）。
  - ベッドやソファで寝ている、床に座っている、ストレッチや体操をしている、立っている・歩いている：低く（0.2 以下）。
  - 写りが悪い・体の一部しか見えないなど、迷うとき：中くらい（0.4〜0.6）。
  - 人が写っていなければ 0。
- description：家族に送る日本語 1〜2 文。どこで（台所の床、歩道など）、どんな姿勢か。人がいなければ「人は写っていません」。
"""


@dataclass(frozen=True)
class Verdict:
    person_visible: bool
    fallen_likelihood: float   # 0〜1。床に倒れている見込み
    description: str           # 家族に送る日本語 1〜2 文


class VisionError(Exception):
    """利用者に見せる日本語の短い文。"""


Judge = Callable[[bytes, str], Verdict]   # (画像のバイト列, Content-Type) -> Verdict


def _verdict(value: dict) -> Verdict:
    likelihood = float(value["fallen_likelihood"])
    if not 0.0 <= likelihood <= 1.0:
        raise VisionError(MSG_UNREADABLE)
    return Verdict(value["person_visible"], likelihood,
                   value["description"].strip()[:DESCRIPTION_MAX])


class OpenRouterVision:
    """OpenRouter の画像対応モデルに 1 枚ずつ聞く。"""

    def __init__(self, api_key: str, model: str, timeout_s: float = 30.0, post=post_http,
                 url: str = OPENROUTER_URL):
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.post = post
        self.url = url

    def __call__(self, image: bytes, content_type: str) -> Verdict:
        url = f"data:{content_type};base64,{base64.b64encode(image).decode()}"
        content = [{"type": "text", "text": PROMPT}, {"type": "image_url", "image_url": {"url": url}}]
        try:
            value = ask_json(self.api_key, self.model, content, VERDICT_SCHEMA, "fall_verdict",
                             self.timeout_s, post=self.post, url=self.url)
        except OpenRouterError as exc:
            if exc.kind == "http":
                raise VisionError(f"画像の判断に失敗しました（HTTP {exc.status}）") from None
            raise VisionError(str(exc)) from None   # 鍵・読めない・つながらない は、その文のまま
        return _verdict(value)


class FakeVision:
    """画像の名前で答える偽の AI：fallen… は倒れている、empty… は人なし、ほかは立っている。"""

    def __init__(self, name_of: Callable[[], str]):
        self.name_of = name_of

    def __call__(self, image: bytes, content_type: str) -> Verdict:
        name = self.name_of() or ""
        if name.startswith("fallen"):
            return Verdict(True, 0.9, "（偽の AI）床に人が倒れています")
        if name.startswith("empty"):
            return Verdict(False, 0.0, "（偽の AI）人は写っていません")
        return Verdict(True, 0.05, "（偽の AI）人が立っています")


def openrouter_vision(env: Mapping[str, str]) -> OpenRouterVision:
    """OPENROUTER_API_KEY と VISION_MODEL（空なら DEFAULT_MODEL）で。鍵が空なら ValueError。"""
    key = (env.get("OPENROUTER_API_KEY") or "").strip()
    if not key:
        raise ValueError("env.txt の OPENROUTER_API_KEY が空です")
    model = (env.get("VISION_MODEL") or "").strip() or DEFAULT_MODEL
    return OpenRouterVision(key, model)


def make_vision(env: Mapping[str, str], name_of: Callable[[], str]) -> tuple[Judge, str]:
    """(判断する関数, 画面に出す名前)。WATCH_VISION が空か fake なら偽物、openrouter なら OpenRouter。
    設定がおかしければ ValueError。"""
    raw = env.get("WATCH_VISION") or ""
    kind = raw.strip().lower() or "fake"
    if kind == "fake":
        return FakeVision(name_of), FAKE_LABEL
    if kind == "openrouter":
        judge = openrouter_vision(env)
        return judge, f"OpenRouter（{judge.model}）"
    raise ValueError(f"WATCH_VISION は fake か openrouter にしてください（今: {raw!r}）")
