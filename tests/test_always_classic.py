"""いつも公式の ClassicWalk（api 2049、{"data": true}）で歩く：立つたびに入れ、立っていて入っていなければ先に入れる。"""

from types import SimpleNamespace

import pytest

from go2_nl_control.actions import (ACTIONS, BALANCE_STAND, CLASSIC_WALK, GAIT_SWITCH_S, HELLO, LYING, MOVE,
                                    STAND_UP, STANDING, STOP_MOVE, sequence_parameter, state_from_error_code)
from go2_nl_control.executor import Command, Executor
from go2_nl_control.supervisor import CLEAR, Step
from gazebo.bridge_core import BridgeCore, api_name
from sim.sim_core import SimGo2, gait_code, parse_gait
from voice_ltl import follow
from voice_ltl.session import BUSY_S, MSG_SETTLING, DirectSimLink, Session

from test_bridge_core import standing_core
from test_follow import walker  # noqa: F401（fixture）
from test_session import drive, gestures, llm_for, make

ON = {"data": True}


# ---- 動作の一覧 ----

def test_classic_walk_is_the_official_api_id():
    assert CLASSIC_WALK == 2049   # unitree_sdk2 の sport_api（ROBOT_SPORT_API_ID_CLASSICWALK）


@pytest.mark.parametrize("action", ["stand", "rise_sit"])
def test_standing_up_ends_in_classic_walk(action):
    assert ACTIONS[action].sequence[-1] == (CLASSIC_WALK, GAIT_SWITCH_S)


def test_only_standing_up_sends_classic_walk():
    sends = {name for name, spec in ACTIONS.items() if any(api == CLASSIC_WALK for api, _ in spec.sequence)}
    assert sends == {"stand", "rise_sit"}


def test_classic_walk_is_sent_with_data_true_and_nothing_else_has_a_parameter():
    assert sequence_parameter(CLASSIC_WALK) == ON
    assert all(sequence_parameter(api) is None
               for spec in ACTIONS.values() for api, _ in spec.sequence if api != CLASSIC_WALK)
    given = sequence_parameter(CLASSIC_WALK)
    given["data"] = False                              # 渡すのは写し。表は変わらない
    assert sequence_parameter(CLASSIC_WALK) == ON


def test_busy_time_of_classic_walk():
    assert BUSY_S[CLASSIC_WALK] == GAIT_SWITCH_S


def test_executor_stands_up_into_classic_walk():
    ex = Executor(ACTIONS)
    ex.posture = LYING
    ex.load([Step("stand", 0.0)])
    sent, t = ex.tick(0.0, CLEAR, (0.0, 0.0, 0.0)), 0.0
    while ex.busy and t < 20.0:            # 実行器は 1 周期を 0.5 秒までに切るので、10 Hz で回す
        t = round(t + 0.1, 6)
        sent += ex.tick(t, CLEAR, (0.0, 0.0, 0.0))
    assert sent == [Command(STAND_UP), Command(BALANCE_STAND), Command(CLASSIC_WALK, ON)]
    assert str(sent[-1]) == '2049 {"data": true}'
    assert not ex.busy and ex.posture == STANDING


# ---- 偽の Go2 ----

@pytest.mark.parametrize("parameter,gait", [('{"data": true}', "classic"), ('{"data": false}', "agile"),
                                            ('{"data": 1}', None), ("{}", None), ("", None), ("[true]", None),
                                            ("null", None)])
def test_parse_gait(parameter, gait):
    assert parse_gait(parameter) == gait


@pytest.mark.parametrize("code,gait,reported", [
    (1013, None, 1013), (1015, None, 1015), (1013, "classic", 2010), (1015, "classic", 2010),
    (1013, "agile", 100), (1015, "agile", 100), (1004, "classic", 1004), (1002, "classic", 1002),
    (1007, "agile", 1007), (1001, "classic", 1001)])
def test_gait_code(code, gait, reported):
    assert gait_code(code, gait) == reported


def test_sim_classic_walk_reports_2010_and_still_walks():
    sim = SimGo2(posture=STANDING)
    sim.handle(CLASSIC_WALK, '{"data": true}', 0.0)
    assert sim.gait == "classic" and CLASSIC_WALK in sim.accepted
    sim.step(1.5)
    assert sim.reported_code == 2010 and state_from_error_code(sim.reported_code) == STANDING
    sim.handle(MOVE, '{"x": 0.3, "y": 0, "z": 0}', 1.5)
    for t in (1.6, 1.8, 2.0, 2.2, 2.4):
        sim.step(t)
    assert sim.x > 0.2 and sim.reported_code == 2010
    sim.handle(STOP_MOVE, "", 2.5)
    sim.step(2.6)
    assert sim.reported_code == 2010


def test_sim_ignores_classic_walk_unless_standing_or_with_a_bad_parameter():
    lying = SimGo2(posture=LYING)
    lying.handle(CLASSIC_WALK, '{"data": true}', 0.0)
    assert lying.gait is None and CLASSIC_WALK not in lying.accepted
    sim = SimGo2(posture=STANDING)
    sim.handle(CLASSIC_WALK, '{"data": "yes"}', 0.0)
    assert sim.gait is None and CLASSIC_WALK not in sim.accepted


# ---- Gazebo の橋渡し ----

def test_bridge_accepts_classic_walk_as_pretend():
    b = standing_core()
    assert api_name(CLASSIC_WALK) == "ClassicWalk 2049"
    b.handle(CLASSIC_WALK, '{"data": true}', 10.0)
    assert b.step(10.0) is None                        # controller には何も送らない（歩き方は同じ）
    assert b.gait == "classic" and "Gazebo では歩き方は変わりません" in b.notes[-1]
    b.step(12.0)
    assert b.error_code == 1013 and b.reported_code == 2010


def test_bridge_refuses_classic_walk_while_lying_or_with_a_bad_parameter():
    b = BridgeCore(0.0)
    b.handle(CLASSIC_WALK, '{"data": true}', 0.0)
    assert b.gait is None and "受け付けません" in b.notes[-1]
    s = standing_core()
    s.handle(CLASSIC_WALK, "{}", 10.0)
    assert s.gait is None and "受け付けません" in s.notes[-1]


# ---- アプリ（偽の Go2 と、音声のかわりの式） ----

def test_standing_up_from_lying_ends_in_classic_walk(tmp_path):
    sess, link = make(tmp_path, llm_for("F hello"))
    sess.submit_text("挨拶して"); drive(sess, link, 25)
    assert sess.snapshot()["status"] == "done"
    assert gestures(link) == [STAND_UP, BALANCE_STAND, CLASSIC_WALK, HELLO]
    assert link.sim.reported_code == 2010


def test_a_standing_go2_is_put_in_classic_walk_before_the_plan(tmp_path):
    """電源を入れて自分で立った Go2 など、立っていて ClassicWalk でない（2010 でない）ときは、先に入れる。"""
    sess, link = make(tmp_path, llm_for("F moved_forward"), sim=SimGo2(posture=STANDING))
    sess.submit_text("前に進んで")
    seen = set()
    for _ in range(int(GAIT_SWITCH_S / 0.1)):
        drive(sess, link, 0.1)
        seen.add(sess.snapshot()["message"])
    assert MSG_SETTLING in seen                        # 新しい文言は作らない（ページの知らせは「待つ」のまま）
    drive(sess, link, 15)
    snap = sess.snapshot()
    assert snap["status"] == "done" and any("ClassicWalk にします" in line for line in snap["log"])
    accepted = link.sim.accepted
    assert accepted.count(CLASSIC_WALK) == 1 and accepted.index(CLASSIC_WALK) < accepted.index(MOVE)
    assert link.sim.x > 0.3 and link.sim.reported_code == 2010


def test_nothing_is_sent_when_already_in_classic_walk(tmp_path):
    sim = SimGo2(posture=STANDING)
    sim.gait = "classic"
    sess, link = make(tmp_path, llm_for("F hello"), sim=sim)
    sess.submit_text("挨拶して"); drive(sess, link, 10)
    assert sess.snapshot()["status"] == "done" and gestures(link) == [HELLO]


def test_standing_lock_gets_balance_stand_then_classic_walk(tmp_path):
    sim = SimGo2()
    sim.error_code = 1002           # リモコンの StandUp の後など（歩けない立ち方）
    sess, link = make(tmp_path, llm_for("F hello"), sim=sim)
    sess.submit_text("挨拶して"); drive(sess, link, 15)
    assert sess.snapshot()["status"] == "done"
    assert gestures(link) == [BALANCE_STAND, CLASSIC_WALK, HELLO]


class OldFirmware(DirectSimLink):
    """ClassicWalk の無い Go2（ソフト V1.1.6 より前）：2049 を受け付けず、1013 のまま。"""

    def __init__(self, sim):
        super().__init__(sim)
        self.sent = []

    def send(self, cmd):
        self.sent.append(cmd.api_id)
        if cmd.api_id != CLASSIC_WALK:
            super().send(cmd)


def test_a_go2_without_classic_walk_still_runs_the_plan(tmp_path):
    link = OldFirmware(SimGo2(posture=STANDING))
    sess = Session(link, llm_for("F hello", "F hello"), None, tmp_path, background=False)
    sess.submit_text("挨拶して"); drive(sess, link, 10)
    assert sess.snapshot()["status"] == "done" and link.sent.count(CLASSIC_WALK) == 1
    assert gestures(link) == [HELLO] and link.sim.reported_code == 1013
    sess.submit_text("挨拶して"); drive(sess, link, 10)   # 指示ごとに 1 回だけ試す
    assert sess.snapshot()["status"] == "done" and link.sent.count(CLASSIC_WALK) == 2


# ---- 追従のページの「立つ」 ----

def test_follow_page_stand_also_ends_in_classic_walk(walker, monkeypatch):  # noqa: F811
    monkeypatch.setitem(follow.ACTIONS, "stand", SimpleNamespace(
        sequence=((STAND_UP, 0), (BALANCE_STAND, 0), (CLASSIC_WALK, 0))))
    walker.link.posture.side_effect = [LYING, STANDING]
    assert walker.stand() == "Go2 が立ちました"
    sent = [args.args[0] for args in walker.link.send.call_args_list]
    assert sent == [Command(STAND_UP), Command(BALANCE_STAND), Command(CLASSIC_WALK, ON)]
