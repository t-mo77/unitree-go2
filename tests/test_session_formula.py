"""Session.submit_formula（LLM を通さず式を渡す入口）と、見守りが使う小さな窓口。"""
import threading
import time

import pytest
from go2_nl_control.actions import STOP_MOVE

from sim.sim_core import SimGo2
from voice_ltl.llm import FakeLLM
from voice_ltl.session import BUSY, DirectSimLink, Session


def llm_for(*formulas):
    return FakeLLM([{"formula": f, "unsupported": []} for f in formulas])


def make(tmp_path, llm, sim=None, transcribe=None, background=False):
    link = DirectSimLink(sim or SimGo2())
    return Session(link, llm, transcribe, tmp_path, background=background), link


def drive(session, link, seconds, dt=0.1):
    """Advance the simulated time: link.advance(now) then session.tick(now), every dt."""
    end = link.now + seconds
    while link.now < end - 1e-9:
        now = round(link.now + dt, 6)
        link.advance(now)
        session.tick(now)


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


def test_status_matches_snapshot_while_transcribing(tmp_path):
    gate = threading.Event()

    def transcribe(audio):
        gate.wait(5)
        return "挨拶して"

    sess = Session(DirectSimLink(SimGo2()), llm_for("F hello"), transcribe, tmp_path, background=True)
    try:
        sess.submit_audio(b"x")
        end = time.monotonic() + 2.0
        while sess.status() != "transcribing" and time.monotonic() < end:
            time.sleep(0.01)
        assert sess.status() == sess.snapshot()["status"] == "transcribing"
    finally:
        gate.set()


def test_stop_listeners_called_on_button_and_stop_word(tmp_path):
    sess, _ = make(tmp_path, FakeLLM([]))
    calls = []
    sess.add_stop_listener(lambda: calls.append("a"))
    sess.stop()
    sess.submit_text("止まって")
    assert calls == ["a", "a"]


def test_stop_listener_exception_does_not_break_stop(tmp_path):
    sess, link = make(tmp_path, FakeLLM([]))
    sess.add_stop_listener(lambda: 1 / 0)
    sess.stop()
    assert sess.status() == "idle"
    assert link.sim.accepted[-1] == STOP_MOVE


def test_new_voice_instruction_supersedes_formula(tmp_path):
    sess, link = make(tmp_path, llm_for("F hello"))
    gen = sess.submit_formula("F turned_left", "（見守り）")
    drive(sess, link, 1)
    sess.submit_text("挨拶して")
    assert sess.generation() != gen


def test_submit_formula_refused_for_a_stale_generation(tmp_path):
    sess, _ = make(tmp_path, FakeLLM([]))
    g = sess.generation()
    sess.stop()                                   # 止めると generation が進む
    assert sess.submit_formula("F turned_left", "（見守り）", expect_gen=g) is None
    assert sess.submit_formula("F turned_left", "（見守り）", expect_gen=sess.generation()) is not None
