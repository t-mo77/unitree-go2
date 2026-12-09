"""声かけの返事の判断（voice_ltl/reply_judge.py）。本物の OpenRouter は呼ばない。"""
from unittest.mock import Mock

import pytest

from tests.test_openrouter import fake_post
from voice_ltl.reply_judge import (REPLY_SCHEMA, FakeReplyJudge, OpenRouterReplyJudge, ReplyVerdict,
                                   judge_reply, make_reply_judge, urgent_help)


@pytest.mark.parametrize("text", ["助けて", "た す け て！", "救急車を呼んで", "動けないです", "起きられない…"])
def test_urgent_words_skip_the_ai(text):
    ai = Mock(side_effect=AssertionError("呼ばない"))
    assert urgent_help(text)
    assert judge_reply(text, ai) == ReplyVerdict("help", "助けを求める言葉がありました", "words")


@pytest.mark.parametrize("text", ["", "、。", "   "])
def test_empty_is_unclear_without_ai(text):
    ai = Mock(side_effect=AssertionError("呼ばない"))
    assert judge_reply(text, ai).kind == "unclear"


def test_other_text_goes_to_the_ai():
    answer = ReplyVerdict("help", "足をひねっている", "ai")
    ai = Mock(return_value=answer)
    assert judge_reply("足をひねったみたい", ai) is answer
    ai.assert_called_once_with("足をひねったみたい")


@pytest.mark.parametrize("text", ["大丈夫です", "大丈夫じゃない"])
def test_okay_words_are_never_judged_by_words_alone(text):
    # 「大丈夫」は否定もあるので、言葉の速い判定では決めない（AI に回す）
    assert not urgent_help(text)
    ai = Mock(return_value=ReplyVerdict("unclear", "x", "ai"))
    judge_reply(text, ai)
    ai.assert_called_once()


@pytest.mark.parametrize("text,kind", [
    ("大丈夫です", "ok"), ("へいき", "ok"), ("平気だよ", "ok"),
    ("大丈夫じゃない", "help"), ("大丈夫ではないです", "help"), ("だいじょうぶじゃない", "help"),
    ("痛い", "help"), ("無理", "help"), ("だめ", "help"), ("助けて", "help"),
    ("こんにちは", "unclear"), ("", "unclear"),
])
def test_fake_judge(text, kind):
    verdict = FakeReplyJudge()(text)
    assert verdict.kind == kind and verdict.by == "fake"


def test_openrouter_judge_body_and_answer():
    sent = {}
    judge = OpenRouterReplyJudge("k", "m", post=fake_post(sent, reply={"judgement": "help", "reason": "痛がっている"}))
    assert judge("足が痛い") == ReplyVerdict("help", "痛がっている", "ai")
    content = sent["body"]["messages"][0]["content"]
    assert isinstance(content, str) and "返事：「足が痛い」" in content
    assert sent["body"]["response_format"]["json_schema"]["schema"] == REPLY_SCHEMA
    assert sent["body"]["model"] == "m"


@pytest.mark.parametrize("status,reply", [(500, {}), (401, {}), (200, {"judgement": "maybe", "reason": "x"}),
                                          (200, "not json")])
def test_openrouter_judge_failure_is_unclear(status, reply):
    verdict = OpenRouterReplyJudge("k", "m", post=fake_post({}, reply=reply, status=status))("うーん")
    assert verdict.kind == "unclear" and verdict.by == "error" and verdict.reason


def test_make_reply_judge():
    assert isinstance(make_reply_judge({}), FakeReplyJudge)
    assert isinstance(make_reply_judge({"WATCH_VISION": "fake"}), FakeReplyJudge)
    judge = make_reply_judge({"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k"})
    assert isinstance(judge, OpenRouterReplyJudge) and judge.model == "google/gemini-3-flash-preview"
    judge = make_reply_judge({"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k", "VISION_MODEL": "a/b"})
    assert judge.model == "a/b" and judge.api_key == "k"
    with pytest.raises(ValueError):
        make_reply_judge({"WATCH_VISION": "openrouter"})
    with pytest.raises(ValueError):
        make_reply_judge({"WATCH_VISION": "magic"})
