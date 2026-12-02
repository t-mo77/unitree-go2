"""見守りの目：Go2 の前のカメラの 1 枚を、画像を読める AI に送って「倒れている人がいるか」を聞く。

- OpenRouterVision：OpenRouter の Chat Completions。content に文と画像（data URL）を並べ、答えは
  JSON スキーマで縛る（VERDICT_SCHEMA）。HTTP で送る部分などは llm.py の OpenRouterLLM と共用。
- FakeVision：画像の名前で答える偽物。ネットにつながず、お金もかからない（偽の Go2 と偽のカメラ用）。
- make_vision(env, name_of)：env.txt の WATCH_VISION（fake / openrouter）と VISION_MODEL で選ぶ。

家の中の写真を OpenRouter（とその先の AI の会社）に送ることになる。ログには画像の base64 も
API キーも出さない（相手の返事にそれが混じっていても伏せる）。
"""
import base64
import json
import logging
import re
from dataclasses import dataclass
from typing import Callable, Mapping

from voice_ltl.llm import (MSG_REDACTED, OPENROUTER_URL, _FENCE, LLMError, _matches_schema, _post,
                           _redacted_head)

log = logging.getLogger(__name__)

DEFAULT_MODEL = "google/gemini-3-flash-preview"
FAKE_LABEL = "偽物（画像の名前で判断）"
DESCRIPTION_MAX = 200
MSG_UNREADABLE = "AI の答えが読めませんでした"
MSG_BAD_KEY = "OpenRouter の API キーが使えません（env.txt の OPENROUTER_API_KEY）"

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

PROMPT = """あなたは、一人暮らしの高齢者の家で見守りをするロボット犬の目です。
写真は、床から 30 cm ほどの高さにあるロボットの前のカメラで撮ったものです。
写っている人が「床に倒れていて、自分で起き上がれなさそうか」を判断してください。

次の JSON だけを返してください。
- person_visible：人が写っていれば true、いなければ false。
- fallen_likelihood：床に倒れている見込み（0 から 1）。答えへの自信ではなく、倒れている見込みの高さ。
  - 床に横たわって動けなさそう、うつ伏せ・横向きで床に伸びている、家具のそばで崩れ落ちている：高く（0.7 以上）。
  - ベッドやソファで寝ている、床に座っている、ストレッチや体操をしている、立っている・歩いている：低く（0.2 以下）。
  - 写りが悪い・体の一部しか見えないなど、迷うとき：中くらい（0.4〜0.6）。
  - 人が写っていなければ 0。
- description：家族に送る日本語 1〜2 文。どこで（台所の床、廊下など）、どんな姿勢か。人がいなければ「人は写っていません」。
"""

_DATA_URL = re.compile(r"data:[^\"'\s,;]*;base64,[A-Za-z0-9+/=]+")


@dataclass(frozen=True)
class Verdict:
    person_visible: bool
    fallen_likelihood: float   # 0〜1。床に倒れている見込み
    description: str           # 家族に送る日本語 1〜2 文


class VisionError(Exception):
    """利用者に見せる日本語の短い文。"""


Judge = Callable[[bytes, str], Verdict]   # (画像のバイト列, Content-Type) -> Verdict


def _verdict(value) -> Verdict:
    if not isinstance(value, dict) or not _matches_schema(value, VERDICT_SCHEMA):
        raise VisionError(MSG_UNREADABLE)
    likelihood = float(value["fallen_likelihood"])
    if not 0.0 <= likelihood <= 1.0:
        raise VisionError(MSG_UNREADABLE)
    return Verdict(value["person_visible"], likelihood,
                   value["description"].strip()[:DESCRIPTION_MAX])


class OpenRouterVision:
    """OpenRouter の画像対応モデルに 1 枚ずつ聞く。"""

    def __init__(self, api_key: str, model: str, timeout_s: float = 30.0, post=_post,
                 url: str = OPENROUTER_URL):
        self.api_key, self.model, self.timeout_s = api_key, model, timeout_s
        self.post, self.url = post, url

    def _safe_head(self, text: str | None) -> str:
        """ログ用：相手の返事の先頭。画像の data URL と API キーは伏せる。"""
        text = _DATA_URL.sub("data:…", text or "")
        if self.api_key:
            text = text.replace(self.api_key, MSG_REDACTED)
        return _redacted_head(text)

    def __call__(self, image: bytes, content_type: str) -> Verdict:
        url = f"data:{content_type};base64,{base64.b64encode(image).decode()}"
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": url}},
            ]}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "fall_verdict", "strict": True, "schema": VERDICT_SCHEMA}},
            "provider": {"require_parameters": True},
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "X-Title": "go2-voice-ltl"}
        try:
            resp = self.post(self.url, headers, body, self.timeout_s)
        except LLMError as exc:          # つながらない・時間切れ（文は llm._post が作る）
            raise VisionError(str(exc)) from None
        if resp.status_code in (401, 403):
            raise VisionError(MSG_BAD_KEY)
        if resp.status_code != 200:
            log.warning("OpenRouter（画像）HTTP %s: %s", resp.status_code, self._safe_head(resp.text))
            raise VisionError(f"画像の判断に失敗しました（HTTP {resp.status_code}）")
        try:
            content = resp.json()["choices"][0]["message"]["content"]
            m = _FENCE.match(content)
            value = json.loads(m.group(1) if m else content)
        except (TypeError, ValueError, KeyError, IndexError):
            log.warning("OpenRouter（画像）の返事: %s", self._safe_head(resp.text))
            raise VisionError(MSG_UNREADABLE) from None
        try:
            return _verdict(value)
        except VisionError:
            log.warning("OpenRouter（画像）の返事の形が違います: %s", self._safe_head(resp.text))
            raise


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


def make_vision(env: Mapping[str, str], name_of: Callable[[], str]) -> tuple[Judge, str]:
    """(判断する関数, 画面に出す名前)。WATCH_VISION：空か fake なら偽物、openrouter なら OpenRouter
    （VISION_MODEL。空なら DEFAULT_MODEL）。設定がおかしければ ValueError。"""
    raw = env.get("WATCH_VISION") or ""
    kind = raw.strip().lower() or "fake"
    if kind == "fake":
        return FakeVision(name_of), FAKE_LABEL
    if kind == "openrouter":
        key = (env.get("OPENROUTER_API_KEY") or "").strip()
        if not key:
            raise ValueError("WATCH_VISION=openrouter には env.txt の OPENROUTER_API_KEY が要ります")
        model = (env.get("VISION_MODEL") or "").strip() or DEFAULT_MODEL
        return OpenRouterVision(key, model), f"OpenRouter（{model}）"
    raise ValueError(f"WATCH_VISION は fake か openrouter にしてください（今: {raw!r}）")
