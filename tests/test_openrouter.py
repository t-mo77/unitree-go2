"""OpenRouter に JSON で答えさせる呼び出し（voice_ltl/openrouter.py）。本物の OpenRouter は呼ばない。"""
import base64
import importlib
import json
import logging
import sys
from unittest.mock import ANY

import pytest

from voice_ltl.openrouter import OpenRouterError, ask_json, matches_schema

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
IMAGE_B64 = base64.b64encode(bytes(range(256)) * 4).decode()


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status_code, payload, text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def fake_post(sent, reply=None, status=200, text=None, raises=None):
    """受け取った本文を sent に入れ、choices[0].message.content が reply（dict なら JSON）の答えを返す。"""
    def post(url, headers, body, timeout_s):
        sent.update(url=url, headers=headers, body=body, timeout_s=timeout_s)
        if raises is not None:
            raise raises
        content = reply if isinstance(reply, str) else json.dumps(reply)
        payload = {"choices": [{"message": {"content": content}}]}
        return _Resp(status, payload, text if text is not None else json.dumps(payload))
    return post


def test_ask_json_body_and_answer():
    sent = {}
    out = ask_json("k", "m", "文", SCHEMA, "x", 9.0, post=fake_post(sent, reply={"a": "b"}))
    assert out == {"a": "b"}
    body = sent["body"]
    assert body["model"] == "m" and body["temperature"] == 0
    assert body["messages"] == [{"role": "user", "content": "文"}]
    assert body["response_format"] == {"type": "json_schema",
                                       "json_schema": {"name": "x", "strict": True, "schema": ANY}}
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["provider"] == {"require_parameters": True} and sent["timeout_s"] == 9.0
    assert sent["headers"]["Authorization"] == "Bearer k"


@pytest.mark.parametrize("status,reply,kind,code", [
    (401, {}, "key", 401), (403, {}, "key", 403), (502, {}, "http", 502),
    (200, "not json", "unreadable", None), (200, {"b": 1}, "unreadable", None), (200, "[1, 2]", "unreadable", None),
])
def test_ask_json_errors(status, reply, kind, code):
    with pytest.raises(OpenRouterError) as err:
        ask_json("k", "m", "文", SCHEMA, "x", 9.0, post=fake_post({}, reply=reply, status=status))
    assert err.value.kind == kind
    if code is not None:
        assert err.value.status == code


def test_reply_without_choices_is_unreadable():
    def post(url, headers, body, timeout_s):
        return _Resp(200, {"error": "x"}, "{}")
    with pytest.raises(OpenRouterError) as err:
        ask_json("k", "m", "文", SCHEMA, "x", 9.0, post=post)
    assert err.value.kind == "unreadable"


def test_connection_error_passes_through():
    boom = OpenRouterError("connection", "OpenRouter につながりません")
    with pytest.raises(OpenRouterError) as err:
        ask_json("k", "m", "文", SCHEMA, "x", 9.0, post=fake_post({}, raises=boom))
    assert err.value is boom


def test_fenced_answer_is_read():
    post = fake_post({}, reply="```json\n" + json.dumps({"a": "b"}) + "\n```")
    assert ask_json("k", "m", "文", SCHEMA, "x", 9.0, post=post) == {"a": "b"}


def test_enum_is_checked():
    schema = {"type": "object", "properties": {"j": {"type": "string", "enum": ["ok", "help"]}}, "required": ["j"]}
    assert matches_schema({"j": "ok"}, schema)
    assert not matches_schema({"j": "maybe"}, schema)
    with pytest.raises(OpenRouterError):
        ask_json("k", "m", "文", schema, "x", 9.0, post=fake_post({}, reply={"j": "maybe"}))


@pytest.mark.parametrize("status,reply", [(500, {}), (200, "not json"), (200, {"b": 1})])
def test_errors_never_log_data_url_or_key(caplog, status, reply):
    key = "k9Zq7Lp2"   # 秘密らしい言葉を含まない形。行ごと伏せるだけでは守れない
    echo = f"upstream said:\nkey {key}\ndata:image/jpeg;base64,{IMAGE_B64}\n"
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(OpenRouterError):
            ask_json(key, "m", "文", SCHEMA, "x", 9.0, post=fake_post({}, reply=reply, status=status, text=echo))
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert caplog.records
    assert IMAGE_B64[:40] not in logged and key not in logged


def test_vision_does_not_need_llm(monkeypatch):
    monkeypatch.setitem(sys.modules, "voice_ltl.llm", None)   # import されたら ImportError になる
    monkeypatch.delitem(sys.modules, "voice_ltl.vision", raising=False)
    importlib.import_module("voice_ltl.vision")
