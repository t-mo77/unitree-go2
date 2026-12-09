"""画像を AI に送る（OpenRouter）と、偽の AI。本物の OpenRouter は呼ばない。"""
import base64
import json
import logging

import pytest

from tests.test_openrouter import _Resp
from voice_ltl.openrouter import OpenRouterError
from voice_ltl.vision import (DEFAULT_MODEL, VERDICT_SCHEMA, FakeVision, OpenRouterVision, Verdict,
                              VisionError, make_vision, openrouter_vision)

IMAGE = b"\xff\xd8" + bytes(range(256)) * 4    # base64 にすると長い文字列になる
B64 = base64.b64encode(IMAGE).decode()
GOOD = {"person_visible": True, "fallen_likelihood": 0.8, "description": "台所の床に倒れています"}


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


def test_body_has_text_then_image_data_url_and_schema():
    sent = {}
    judge = OpenRouterVision("k", "m", post=fake_post(sent, reply=GOOD))
    v = judge(IMAGE, "image/jpeg")
    content = sent["body"]["messages"][0]["content"]
    assert [c["type"] for c in content] == ["text", "image_url"]
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64," + B64
    assert sent["body"]["model"] == "m"
    assert sent["body"]["temperature"] == 0
    assert sent["body"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "fall_verdict", "strict": True, "schema": VERDICT_SCHEMA}}
    assert sent["body"]["provider"] == {"require_parameters": True}
    assert sent["headers"]["Authorization"] == "Bearer k"
    assert v == Verdict(True, 0.8, "台所の床に倒れています")


def test_png_keeps_its_content_type():
    sent = {}
    OpenRouterVision("k", "m", post=fake_post(sent, reply=GOOD))(b"\x89PNG", "image/png")
    assert sent["body"]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_fenced_json_is_accepted():
    judge = OpenRouterVision("k", "m", post=fake_post({}, reply="```json\n" + json.dumps(GOOD) + "\n```"))
    assert judge(IMAGE, "image/jpeg") == Verdict(True, 0.8, "台所の床に倒れています")


def test_description_is_trimmed_and_cut_to_200():
    reply = dict(GOOD, description="  " + "あ" * 300 + "  ")
    v = OpenRouterVision("k", "m", post=fake_post({}, reply=reply))(IMAGE, "image/jpeg")
    assert v.description == "あ" * 200


def test_integer_likelihood_is_a_float():
    v = OpenRouterVision("k", "m", post=fake_post({}, reply=dict(GOOD, fallen_likelihood=1)))(IMAGE, "image/jpeg")
    assert v.fallen_likelihood == 1.0 and isinstance(v.fallen_likelihood, float)


@pytest.mark.parametrize("reply", [
    {"person_visible": True},
    dict(GOOD, fallen_likelihood=1.5),
    dict(GOOD, fallen_likelihood=-0.1),
    dict(GOOD, fallen_likelihood="0.5"),
    dict(GOOD, person_visible="yes"),
    "not json",
    "[1, 2]",
])
def test_bad_reply_raises_vision_error(reply):
    judge = OpenRouterVision("k", "m", post=fake_post({}, reply=reply))
    with pytest.raises(VisionError, match="AI の答えが読めませんでした"):
        judge(IMAGE, "image/jpeg")


def test_reply_without_choices_is_unreadable():
    def post(url, headers, body, timeout_s):
        return _Resp(200, {"error": "x"}, "{}")
    with pytest.raises(VisionError, match="AI の答えが読めませんでした"):
        OpenRouterVision("k", "m", post=post)(IMAGE, "image/jpeg")


@pytest.mark.parametrize("status", [401, 403])
def test_bad_key_names_the_key(status):
    judge = OpenRouterVision("k", "m", post=fake_post({}, reply=GOOD, status=status))
    with pytest.raises(VisionError, match="OPENROUTER_API_KEY"):
        judge(IMAGE, "image/jpeg")


def test_other_http_error_names_the_code():
    judge = OpenRouterVision("k", "m", post=fake_post({}, reply=GOOD, status=502))
    with pytest.raises(VisionError, match="HTTP 502"):
        judge(IMAGE, "image/jpeg")


def test_connection_error_keeps_its_message():
    judge = OpenRouterVision("k", "m", post=fake_post({}, raises=OpenRouterError("connection", "OpenRouter につながりません")))
    with pytest.raises(VisionError, match="OpenRouter につながりません"):
        judge(IMAGE, "image/jpeg")


# 返事に画像とキーがそのまま混じっても伏せる。1 つ目のキーは秘密らしい言葉を含まず、ログに出る
# 先頭 300 字の中の別の行にあるので、行ごと伏せる仕組み（_redacted_head）だけでは守れない
ECHOES = [
    ("k9Zq7Lp2", "upstream said:\nkey k9Zq7Lp2\ndata:image/jpeg;base64," + B64 + "\n"),
    ("secret-key-123", '{"echo": "data:image/jpeg;base64,' + B64 + '", "auth": "secret-key-123"}'),
]


@pytest.mark.parametrize("key,echo", ECHOES)
@pytest.mark.parametrize("status,reply", [(500, GOOD), (200, "not json"), (200, {"person_visible": True})])
def test_errors_never_log_image_or_key(caplog, key, echo, status, reply):
    judge = OpenRouterVision(key, "m", post=fake_post({}, reply=reply, status=status, text=echo))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(VisionError):
            judge(IMAGE, "image/jpeg")
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert caplog.records
    assert B64[:40] not in logged
    assert key not in logged


@pytest.mark.parametrize("name,expect", [
    ("fallen_person", Verdict(True, 0.9, "（偽の AI）床に人が倒れています")),
    ("fallen_kitchen", Verdict(True, 0.9, "（偽の AI）床に人が倒れています")),
    ("empty_room", Verdict(False, 0.0, "（偽の AI）人は写っていません")),
    ("standing_person", Verdict(True, 0.05, "（偽の AI）人が立っています")),
    ("", Verdict(True, 0.05, "（偽の AI）人が立っています")),
])
def test_fake_vision_by_name(name, expect):
    assert FakeVision(lambda: name)(IMAGE, "image/png") == expect


def test_fake_vision_reads_the_name_each_time():
    names = iter(["empty_room", "fallen_person"])
    judge = FakeVision(lambda: next(names))
    assert judge(IMAGE, "image/png").person_visible is False
    assert judge(IMAGE, "image/png").fallen_likelihood == 0.9


def test_make_vision_config():
    judge, label = make_vision({}, lambda: "fallen_person")
    assert isinstance(judge, FakeVision) and label == "偽物（画像の名前で判断）"
    assert make_vision({"WATCH_VISION": " FAKE "}, lambda: "")[1] == "偽物（画像の名前で判断）"
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        make_vision({"WATCH_VISION": "openrouter"}, lambda: "")
    with pytest.raises(ValueError, match="WATCH_VISION"):
        make_vision({"WATCH_VISION": "magic"}, lambda: "")
    judge, label = make_vision({"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k"}, lambda: "")
    assert isinstance(judge, OpenRouterVision)
    assert label == "OpenRouter（google/gemini-3-flash-preview）"
    _, label = make_vision({"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k",
                            "VISION_MODEL": "anthropic/claude-haiku-4.5"}, lambda: "")
    assert label == "OpenRouter（anthropic/claude-haiku-4.5）"


def test_openrouter_vision_reads_the_key_and_the_model():
    judge = openrouter_vision({"OPENROUTER_API_KEY": " k ", "VISION_MODEL": "vendor/eyes"})
    assert (judge.api_key, judge.model) == ("k", "vendor/eyes")
    assert openrouter_vision({"OPENROUTER_API_KEY": "k"}).model == DEFAULT_MODEL
    with pytest.raises(ValueError, match="env.txt の OPENROUTER_API_KEY が空です"):
        openrouter_vision({"OPENROUTER_API_KEY": "  "})
