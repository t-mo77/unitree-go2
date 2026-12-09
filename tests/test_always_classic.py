"""ClassicWalk の既定動作と、追尾の歩行モード切り替え。"""

import logging
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from go2_nl_control.actions import (ACTIONS, BALANCE_STAND, CLASSIC, CLASSIC_WALK, HELLO, LYING, MOVE, STAND_UP,
                                    STANDING)
from go2_nl_control.executor import STOP, Command
from gazebo.bridge_core import BridgeCore
from sim.sim_core import SimGo2
from voice_ltl import follow

from test_bridge_core import standing_core
from test_follow import walker  # noqa: F401（fixture）

ON = '{"data": true}'
AGILE = 1013   # 立っていて、ClassicWalk でない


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


@pytest.mark.parametrize("posture,parameter", [(LYING, ON), (STANDING, '{"data": 1}'), (STANDING, "{}"),
                                               (STANDING, "")])
def test_classic_walk_requires_standing_and_a_boolean_flag(posture, parameter):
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


@pytest.mark.parametrize("make", [lambda: SimGo2(posture=STANDING), standing_core])
def test_simulated_go2_can_leave_classic_walk(make):
    robot = make()
    robot.handle(CLASSIC_WALK, ON, 10.0)
    robot.step(12.0)
    assert robot.reported_code == CLASSIC
    robot.handle(CLASSIC_WALK, '{"data": false}', 12.0)
    robot.step(14.0)
    assert robot.reported_code == 1013


# ---- 追従のページ（voice_ltl/follow.py） ----

def sent(walker):  # noqa: F811
    return [args.args[0] for args in walker.link.send.call_args_list]


def test_stand_from_lying_ends_in_classic_walk(walker, monkeypatch):  # noqa: F811
    monkeypatch.setitem(follow.ACTIONS, "stand", SimpleNamespace(      # 待ちを 0 にした本物の並び
        sequence=tuple((api, 0) for api, _ in ACTIONS["stand"].sequence)))
    walker.link.posture.side_effect = [LYING, STANDING]
    assert walker.stand() == "Go2 が立ちました"
    assert sent(walker) == [Command(STAND_UP), Command(BALANCE_STAND), Command(CLASSIC_WALK)]


@pytest.mark.parametrize("after,answer", [(CLASSIC, "Go2 を ClassicWalk にしました"),
                                          (AGILE, "Go2 を ClassicWalk にしました。" + follow.CLASSIC_NOT_ENTERED)])
def test_stand_puts_a_standing_go2_in_classic_walk(walker, monkeypatch, after, answer):  # noqa: F811
    monkeypatch.setattr(follow, "TO_CLASSIC", ((CLASSIC_WALK, 0),))
    walker.link.error_code.side_effect = [AGILE, after]
    assert walker.stand() == answer and sent(walker) == [Command(CLASSIC_WALK)]


def test_stand_sends_nothing_when_already_classic(walker):  # noqa: F811
    assert walker.stand() == "Go2 は立っています" and sent(walker) == []


def test_walk_mode_applies_and_still_leaves_classic_off_when_following(walker, monkeypatch):
    monkeypatch.setattr(follow, "CLASSIC_WAIT_S", 0)
    app = follow.create_follow_app(walker, 8810, walker.positions)
    page = "http://localhost:8810"
    client = TestClient(app, base_url=page, headers={"origin": page})
    path = "/api/walk-mode"
    walker.positions.stationary_after.return_value = False
    assert client.post(f"{path}/standard").status_code == 409
    assert sent(walker) == [] and walker.classic_walk

    walker.positions.stationary_after.return_value = True
    assert client.post(f"{path}/standard").status_code == 409  # The robot still reports Classic.
    assert walker.classic_walk
    walker.link.error_code.side_effect = [CLASSIC, AGILE]
    assert client.post(f"{path}/standard").status_code == 200
    assert sent(walker)[-1] == Command(CLASSIC_WALK, {"data": False})
    assert not walker.classic_walk

    walker.link.error_code.side_effect = None
    walker.link.error_code.return_value = AGILE
    walker.link.send.reset_mock()
    assert walker.stand() == "Go2 は立っています"
    walker.owner = threading.Event()
    assert client.post(f"{path}/classic").status_code == 409
    for _ in range(10):
        walker._tick(0.1)
    assert sent(walker) and all(cmd.api_id == MOVE for cmd in sent(walker))
    assert client.post(f"{path}/unsupported").status_code == 422
    walker.owner = None
    walker.link.error_code.side_effect = [AGILE, CLASSIC]
    assert client.post(f"{path}/classic").status_code == 200
    assert sent(walker)[-1] == Command(CLASSIC_WALK)
    assert walker.classic_walk


@pytest.mark.parametrize("after,notice", [(CLASSIC, ""), (AGILE, follow.CLASSIC_NOT_ENTERED)])
def test_tracking_starts_with_classic_walk(walker, monkeypatch, after, notice):  # noqa: F811
    """追尾の制御は、最初に ClassicWalk を送って CLASSIC_WAIT_S 待ち、確かめてから歩く。入らなくても止めない。"""
    monkeypatch.setattr(follow, "CLASSIC_WAIT_S", 0.01)
    walker.link.error_code.side_effect = [AGILE, after] + [after] * 20
    ticks = []

    def one_tick(dt):
        ticks.append(len(sent(walker)))
        raise RuntimeError("1 周期で終える")
    walker._tick = one_tick
    walker._run()
    assert sent(walker)[0] == Command(CLASSIC_WALK) and ticks == [1]   # 歩く周期の前に送った
    assert walker.notice == notice


def test_tracking_shows_the_notice_with_its_message(walker):  # noqa: F811
    owner = threading.Event()
    walker.owner, walker.message, walker.notice = owner, "リモコンへ歩いています（2.0 m）", follow.CLASSIC_NOT_ENTERED
    assert walker.status(owner) == "リモコンへ歩いています（2.0 m）。" + follow.CLASSIC_NOT_ENTERED


@pytest.mark.parametrize("code,resends", [(AGILE, 2), (CLASSIC, 0)])
def test_tracking_resends_classic_walk_at_most_every_5s(walker, caplog, code, resends):  # noqa: F811
    walker.link.error_code.return_value = code
    with caplog.at_level(logging.INFO, logger=follow.log.name):
        for _ in range(100):                           # 10 秒、0.5 秒ごとに見る
            walker._tick(0.1)
    assert sent(walker).count(Command(CLASSIC_WALK)) == resends
    assert sum("ClassicWalk を送り直します" in r.getMessage() for r in caplog.records) == resends
    assert STOP not in sent(walker) and sent(walker)[-1].api_id == MOVE   # 歩くのは続ける
