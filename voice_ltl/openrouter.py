"""OpenRouter の Chat Completions に、JSON スキーマで縛った答えを返させる呼び出し。

見守りの写真の判断（vision.py）と、声かけの返事の判断（reply_judge.py）が使う。声のページ（llm.py）が
無くなっても動くように、llm.py には頼らない。ログには相手の返事の先頭だけを出し、画像の data URL・
API キー・秘密らしい行は伏せる。
"""
import json
import logging
import re

log = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MSG_REDACTED = "[伏せました]"
MSG_UNREADABLE = "AI の答えが読めませんでした"
MSG_BAD_KEY = "OpenRouter の API キーが使えません（env.txt の OPENROUTER_API_KEY）"
MSG_NO_CONNECTION = "OpenRouter につながりません（インターネットの経路を確かめてください）"

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)
_DATA_URL = re.compile(r"data:[^\"'\s,;]*;base64,[A-Za-z0-9+/=]+")
_SECRET_WORDS = ("sk-", "oauth", "token", "api_key", "api-key", "apikey",
                 "secret", "password", "bearer ", "authorization")
_LONG_VALUE = re.compile(r"=\s*\S{20,}")
_HEAD_CHARS = 300


class OpenRouterError(Exception):
    """kind：key（鍵が使えない）・http（ほかの HTTP の失敗）・unreadable（答えが読めない）・
    connection（つながらない・時間切れ）。文は利用者に見せる日本語。"""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


def post_http(url: str, headers: dict, body: dict, timeout_s: float):
    import httpx   # サーバーを動かすときだけ要る
    try:
        return httpx.post(url, headers=headers, json=body, timeout=timeout_s)
    except httpx.TimeoutException:
        seconds = int(timeout_s) if float(timeout_s).is_integer() else timeout_s
        raise OpenRouterError("connection", f"OpenRouter の返事が {seconds} 秒で返ってきませんでした") from None
    except httpx.HTTPError:
        raise OpenRouterError("connection", MSG_NO_CONNECTION) from None


def matches_schema(value, schema: dict) -> bool:
    """schema の形（type・required・properties・items・enum・null 許容）だけ確かめる。"""
    types = schema.get("type")
    if types is not None:
        types = [types] if isinstance(types, str) else types
        checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "null": lambda v: v is None,
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
            "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        }
        if not any(checks.get(t, lambda v: True)(value) for t in types):
            return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        if any(k not in value for k in schema.get("required", [])):
            return False
        for k, sub in schema.get("properties", {}).items():
            if k in value and not matches_schema(value[k], sub):
                return False
    if isinstance(value, list) and "items" in schema:
        return all(matches_schema(v, schema["items"]) for v in value)
    return True


def _secretish(line: str) -> bool:
    low = line.lower()
    return any(w in low for w in _SECRET_WORDS) or bool(_LONG_VALUE.search(line))


def safe_head(text: str | None, secret: str = "") -> str:
    """ログ用：先頭 300 字。画像の data URL・secret・秘密らしい行は伏せる。"""
    text = _DATA_URL.sub("data:…", text or "")
    if secret:
        text = text.replace(secret, MSG_REDACTED)
    lines = [MSG_REDACTED if _secretish(line) else line for line in text.splitlines()]
    return "\n".join(lines)[:_HEAD_CHARS]


def ask_json(api_key: str, model: str, content, schema: dict, schema_name: str, timeout_s: float,
             post=post_http, url: str = OPENROUTER_URL) -> dict:
    """content（文、または文と画像の並び）を送り、schema に合う JSON の答えを dict で返す。
    失敗は OpenRouterError。"""
    body = {
        "model": model,
        "temperature": 0,
        "messages": [{"role": "user", "content": content}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": schema_name, "strict": True, "schema": schema}},
        "provider": {"require_parameters": True},
    }
    headers = {"Authorization": f"Bearer {api_key}", "X-Title": "go2-voice-ltl"}
    resp = post(url, headers, body, timeout_s)
    if resp.status_code in (401, 403):
        raise OpenRouterError("key", MSG_BAD_KEY, resp.status_code)
    if resp.status_code != 200:
        log.warning("OpenRouter HTTP %s: %s", resp.status_code, safe_head(resp.text, api_key))
        raise OpenRouterError("http", f"OpenRouter が失敗しました（HTTP {resp.status_code}）", resp.status_code)
    try:
        answer = resp.json()["choices"][0]["message"]["content"]
        fenced = _FENCE.match(answer)
        value = json.loads(fenced.group(1) if fenced else answer)
    except (TypeError, ValueError, KeyError, IndexError):
        log.warning("OpenRouter の返事: %s", safe_head(resp.text, api_key))
        raise OpenRouterError("unreadable", MSG_UNREADABLE) from None
    if not isinstance(value, dict) or not matches_schema(value, schema):
        log.warning("OpenRouter の返事の形が違います: %s", safe_head(resp.text, api_key))
        raise OpenRouterError("unreadable", MSG_UNREADABLE)
    return value
