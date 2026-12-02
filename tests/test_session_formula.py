"""Session.submit_formula（LLM を通さず式を渡す）と、見守りが読む status・generation・stop_count。"""
import threading
import time

import pytest

from tests.test_session import drive, llm_for, make
from voice_ltl.llm import FakeLLM
from voice_ltl.session import BUSY


def test_busy_includes_transcribing():
    assert set(BUSY) == {"thinking", "executing", "waiting", "transcribing"}


def test_submit_formula_turns_without_llm(tmp_path):
    llm = FakeLLM([])                      # 呼ばれたら「返事が足りません」で失敗する
    sess, link = make(tmp_path, llm)
    gen = sess.submit_formula("F turned_left", "（見守り）左に回る")
    assert gen is not None and gen == sess.generation()
    drive(sess, link, 30)
    assert sess.status() == "done"
    assert llm.prompts == []
    assert sess.snapshot()["formula"] == "F turned_left"


@pytest.mark.parametrize("busy", ["thinking", "executing", "waiting", "transcribing"])
def test_submit_formula_refused_while_busy(tmp_path, monkeypatch, busy):
    sess, _ = make(tmp_path, FakeLLM([]))
    monkeypatch.setattr(sess, "status", lambda: busy)
    before = sess.generation()
    assert sess.submit_formula("F turned_left", "（見守り）") is None
    assert sess.generation() == before


def test_submit_formula_refused_for_a_stale_generation(tmp_path):
    sess, _ = make(tmp_path, FakeLLM([]))
    g = sess.generation()
    sess.stop()
    assert sess.submit_formula("F turned_left", "（見守り）", expect_gen=g) is None
    assert sess.submit_formula("F turned_left", "（見守り）", expect_gen=sess.generation()) is not None


def test_status_is_transcribing_while_a_recording_is(tmp_path):
    gate = threading.Event()

    def transcribe(audio):
        gate.wait(5)
        return "挨拶して"

    sess, _ = make(tmp_path, llm_for("F hello"), transcribe=transcribe, background=True)
    try:
        sess.submit_audio(b"x")
        end = time.monotonic() + 2.0
        while sess.status() != "transcribing" and time.monotonic() < end:
            time.sleep(0.01)
        assert sess.status() == sess.snapshot()["status"] == "transcribing"
    finally:
        gate.set()


def test_stop_count_counts_the_button_and_stop_words(tmp_path):
    sess, _ = make(tmp_path, FakeLLM([]))
    before = sess.stop_count()
    sess.stop()
    sess.submit_text("止まって")
    assert sess.stop_count() == before + 2


def test_new_voice_instruction_supersedes_formula(tmp_path):
    sess, link = make(tmp_path, llm_for("F hello"))
    gen = sess.submit_formula("F turned_left", "（見守り）")
    drive(sess, link, 1)
    sess.submit_text("挨拶して")
    assert sess.generation() != gen
