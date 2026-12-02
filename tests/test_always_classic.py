"""いつも公式の ClassicWalk（api 2049、{"data": true}）で歩く：立つたびに入れ、立っていて入っていなければ先に入れる。"""

import pytest

from go2_nl_control.actions import ACTIONS, CLASSIC, CLASSIC_WALK, HELLO, LYING, MOVE, STANDING
from go2_nl_control.executor import Command
from gazebo.bridge_core import BridgeCore
from sim.sim_core import SimGo2
from voice_ltl.session import DirectSimLink, Session

from test_bridge_core import standing_core
from test_session import drive, gestures, llm_for, make

ON = '{"data": true}'


@pytest.mark.parametrize("action", ["stand", "rise_sit"])
def test_standing_up_ends_in_classic_walk(action):
    assert ACTIONS[action].sequence[-1][0] == CLASSIC_WALK == 2049   # unitree_sdk2 の ROBOT_SPORT_API_ID_CLASSICWALK


def test_a_classic_walk_command_carries_data_true():
    assert str(Command(CLASSIC_WALK)) == '2049 {"data": true}'
    first, second = Command(CLASSIC_WALK), Command(CLASSIC_WALK)
    first.parameter["data"] = False                    # 1 通ずつ別の dict
    assert second.parameter == {"data": True} and Command(HELLO).parameter is None


# ---- 偽の Go2 と Gazebo の橋渡し（歩き方は変えず、出す error_code だけを Classic にする） ----

def test_fake_go2_reports_classic_and_still_walks():
    sim = SimGo2(posture=STANDING)
    sim.handle(CLASSIC_WALK, ON, 0.0)
    sim.step(1.5)
    assert sim.classic and sim.error_code == 1013 and sim.reported_code == CLASSIC
    sim.handle(MOVE, '{"x": 0.3, "y": 0, "z": 0}', 1.5)
    sim.step(2.0)
    assert sim.x > 0.1 and sim.error_code == 1015 and sim.reported_code == CLASSIC


@pytest.mark.parametrize("posture,parameter", [(LYING, ON), (STANDING, '{"data": false}'), (STANDING, "{}"),
                                               (STANDING, "")])
def test_classic_walk_is_taken_only_standing_with_data_true(posture, parameter):
    sim = SimGo2(posture=posture)
    sim.handle(CLASSIC_WALK, parameter, 0.0)
    assert not sim.classic and CLASSIC_WALK not in sim.accepted
    b = standing_core() if posture == STANDING else BridgeCore(0.0)
    b.handle(CLASSIC_WALK, parameter, 10.0)
    assert not b.classic and "受け付けません" in b.notes[-1]


def test_bridge_takes_classic_walk_as_pretend():
    b = standing_core()
    b.handle(CLASSIC_WALK, ON, 10.0)
    assert b.step(10.0) is None                        # controller には何も送らない（歩き方は同じ）
    b.step(12.0)
    assert b.classic and b.error_code == 1013 and b.reported_code == CLASSIC


# ---- アプリ（偽の Go2 と、音声のかわりの式） ----

def test_a_standing_go2_is_put_in_classic_walk_before_the_plan(tmp_path):
    """電源を入れて自分で立った Go2 など、立っていて Classic でないときは、計画の前に 1 回入れる。"""
    sess, link = make(tmp_path, llm_for("F moved_forward"), sim=SimGo2(posture=STANDING))
    sess.submit_text("前に進んで"); drive(sess, link, 15)
    snap = sess.snapshot()
    assert snap["status"] == "done" and any("ClassicWalk にします" in line for line in snap["log"])
    accepted = link.sim.accepted
    assert accepted.count(CLASSIC_WALK) == 1 and accepted.index(CLASSIC_WALK) < accepted.index(MOVE)
    assert link.sim.reported_code == CLASSIC


def test_nothing_is_sent_when_already_classic(tmp_path):
    sim = SimGo2(posture=STANDING)
    sim.classic = True
    sess, link = make(tmp_path, llm_for("F hello"), sim=sim)
    sess.submit_text("挨拶して"); drive(sess, link, 10)
    assert sess.snapshot()["status"] == "done" and gestures(link) == [HELLO]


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
    for tries in (1, 2):                               # 指示ごとに 1 回だけ試す
        sess.submit_text("挨拶して"); drive(sess, link, 10)
        assert sess.snapshot()["status"] == "done" and link.sent.count(CLASSIC_WALK) == tries
    assert gestures(link) == [HELLO, HELLO] and link.sim.reported_code == 1013
