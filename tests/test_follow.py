import json
import math
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from go2_nl_control.actions import (BALANCE_STAND, LYING, RISE_SIT, SIT, SITTING, STAND_DOWN, STAND_UP,
                                   STANDING)
from go2_nl_control.executor import STOP
from go2_nl_control.perception import PerceptionConfig
from voice_ltl import follow

PAGE = "http://localhost:8810"


def test_browser_timeout_releases_tracking(monkeypatch):
    monkeypatch.setattr(follow, "HEARTBEAT_TIMEOUT", 0.2)
    track = Mock()
    track.status.return_value = "UWB リモコンを追尾中"
    app = follow.create_follow_app(track, 8810, Mock())
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    assert client.get("/").status_code == 200
    assert client.post("/api/text", json={"text": "歩いて"}).status_code == 404
    with client.websocket_connect("ws://localhost:8810/ws/follow") as socket:
        socket.send_text("start")
        assert socket.receive_json()["active"] is True
        assert socket.receive_json()["message"] == "ブラウザとの通信が途切れました"
    track.stop.assert_called_once_with(track.start.call_args.args[0])


def test_positions_are_available_before_start_and_expire(monkeypatch):
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    pose = SimpleNamespace(position=[2, 3], imu_state=SimpleNamespace(rpy=[0, 0, math.pi / 2]),
                           velocity=[0, 0, 0], yaw_speed=0, error_code=follow.CLASSIC)
    remote = SimpleNamespace(distance_est=2, orientation_est=-math.pi / 2, channel=0, error_state=0)
    positions.on_pose(pose)
    positions.on_uwb(remote)

    # Project the measurement using the pose at receipt, even if the Go2 turns before the poll.
    pose.imu_state.rpy[2] = 0
    positions.on_pose(pose)
    track = Mock(spec=follow.WalkToUwb)
    track.plan.return_value = None
    track.goal_position.return_value = None
    app = follow.create_follow_app(track, 8810, positions)
    client = TestClient(app, base_url=PAGE)
    response = client.get("/api/position")
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["go2"] == [2, 3, 0]
    assert data["walk_state"] == {"code": follow.CLASSIC, "label": "ClassicWalk", "standing": True}
    assert data["uwb"]["position"] == pytest.approx([4, 3])
    assert data["uwb"]["channel"] == 0
    track.start.assert_not_called()

    remote.error_state = 5
    positions.on_uwb(remote)
    assert positions.snapshot()["uwb"] == {
        "channel": 0, "error": 5, "distance": None, "bearing": None, "position": None,
    }
    clock.now += 1.1
    assert positions.snapshot() == {"go2": None, "uwb": None}


def test_walk_velocity_turns_first_walks_then_stops_with_hysteresis():
    cfg = follow.WalkConfig()
    # 横にいる：その場で回るだけ（左が正）
    forward, turn, walking = follow.walk_velocity(3.0, math.radians(90), False, cfg)
    assert forward == 0 and turn == pytest.approx(cfg.max_turn) and walking
    # 正面の遠く：最高速で前進
    forward, turn, walking = follow.walk_velocity(3.0, 0.0, False, cfg)
    assert forward == pytest.approx(cfg.max_speed) and turn == 0 and walking
    # 近づくほど遅く、止まる距離で止まる
    slow = follow.walk_velocity(1.2, 0.0, True, cfg)[0]
    assert 0 < slow < cfg.max_speed
    assert follow.walk_velocity(0.9, 0.0, True, cfg) == (0.0, 0.0, False)
    # 止まった後は、行き違いの幅を越えるまで歩き出さない
    assert follow.walk_velocity(1.2, 0.0, False, cfg)[2] is False
    assert follow.walk_velocity(1.4, 0.0, False, cfg)[2] is True
    # 到着後は方位がずれても旋回しない
    assert follow.walk_velocity(0.8, math.radians(-40), False, cfg) == (0.0, 0.0, False)


def test_ramp_limits_speeding_up_only():
    assert follow._ramp_up(0.0, 0.4, 0.06) == pytest.approx(0.06)
    assert follow._ramp_up(0.3, 0.0, 0.06) == 0.0
    assert follow._ramp_up(0.5, -0.5, 0.2) == -0.5
    assert follow._ramp_up(-0.1, -0.5, 0.2) == pytest.approx(-0.3)


def test_follow_settings_update_the_controller_and_validate_ranges(walker):
    client = TestClient(follow.create_follow_app(walker, 8810, walker.positions), base_url=PAGE, headers={"origin": PAGE})
    path = "/api/follow-settings"
    values = client.get(path).json()["settings"]
    values["mode"] = "left"
    values["walk"].update(turn_only=25, stop_distance=1.3)
    values["side"].update(max_speed=0.35, diagonal_limit=15, heading_confirm_s=1.5)
    assert client.put(path, json=values).json() == values
    assert walker.cfg.turn_only == pytest.approx(math.radians(25))
    assert walker.cfg.stop_distance == 1.3
    assert walker.side_cfg.side == 1 and not walker.side_cfg.auto
    assert walker.person.cfg is walker.side_cfg and walker.side_cfg.heading_confirm_s == 1.5
    assert walker.side_cfg.diagonal_limit == pytest.approx(math.radians(15))

    values["side"]["max_speed"] = -1
    assert client.put(path, json=values).status_code == 422
    assert walker.side_cfg.max_speed == 0.35
    values["side"]["max_speed"] = 0.4
    walker.owner = threading.Event()
    assert client.put(path, json=values).status_code == 409
    assert walker.side_cfg.max_speed == 0.35


def test_follow_trial_uses_web_speed_settings_above_old_limits(walker):
    client = TestClient(follow.create_follow_app(walker, 8810, walker.positions), base_url=PAGE, headers={"origin": PAGE})
    path = "/api/follow-settings"
    response = client.get(path).json()
    fields = {(group, name): high for _, group, rows in response["fields"] for name, _, _, _, high in rows}
    assert fields["walk", "max_speed"] is fields["side", "max_speed"] is None
    assert fields["side", "max_lateral"] is fields["side", "max_turn"] is None
    values = response["settings"]
    values["walk"].update(max_speed=2.0, max_turn=1.5)
    values["side"].update(max_speed=2.0, max_lateral=0.5, max_turn=1.5)
    assert client.put(path, json=values).status_code == 200
    walker.positions.measurement.return_value = (4.0, 0.0)
    walker._tick(10.0)
    assert walker.link.send.call_args.args[0].parameter == {"x": 2.0, "y": 0.0, "z": 0.0}
    walker.gazebo_follow = True
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].parameter == {"x": 2.0, "y": 0.0, "z": 0.0, "gazebo_follow": True}


def test_follow_and_lidar_settings_can_be_saved_as_startup_defaults(walker, tmp_path):
    real = follow.follow_settings_path({"FOLLOW_SETTINGS_PROFILE": "lab"}, False, tmp_path)
    gazebo = follow.follow_settings_path({"SIM_KIND": "gazebo", "FOLLOW_SETTINGS_PROFILE": "lab"}, True, tmp_path)
    fake = follow.follow_settings_path({}, True, tmp_path)
    assert (real.name, gazebo.name, fake.name) == ("real-lab.json", "gazebo-lab.json", "fake.json")
    store = follow.FollowSettingsStore(gazebo)
    perception = PerceptionConfig()
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.lidar_settings = positions.lidar_defaults = follow.default_lidar_settings(perception)
    app = follow.create_follow_app(walker, 8810, positions, settings_store=store)
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    path = "/api/follow-settings"
    values = client.get(path).json()["settings"]
    values["walk"]["max_speed"] = 0.3
    assert client.put(path, json=values).status_code == 200
    assert not gazebo.exists()
    assert client.put(path, params={"save_default": True}, json=values).status_code == 200
    assert client.get(path).json()["defaults"] == values

    lidar_path = "/api/lidar-settings"
    lidar_values = client.get(lidar_path).json()["settings"]
    lidar_values.update(enabled=True, ignore_radius_cm=25)
    assert client.put(lidar_path, params={"save_default": True}, json=lidar_values).status_code == 200
    assert client.get(lidar_path).json()["defaults"] == lidar_values
    assert not real.exists() and not fake.exists()

    walk, side, lidar = follow.load_follow_defaults(follow.FollowSettingsStore(gazebo), follow.SideConfig(), perception)
    assert follow.follow_settings(walk, side) == values
    assert lidar.model_dump() == lidar_values
    assert follow.load_follow_defaults(follow.FollowSettingsStore(real), follow.SideConfig(), perception)[0].max_speed == 0.4

    walker.owner = threading.Event()
    values["walk"]["max_speed"] = 0.2
    assert client.put(path, params={"save_default": True}, json=values).status_code == 409
    assert store.read()["follow"]["walk"]["max_speed"] == 0.3


def test_gazebo_enables_lidar_avoidance_by_default(tmp_path):
    store = follow.FollowSettingsStore(tmp_path / "gazebo.json")
    perception = PerceptionConfig()
    assert follow.load_follow_defaults(store, follow.SideConfig(), perception, gazebo=True)[2].enabled
    assert not follow.load_follow_defaults(store, follow.SideConfig(), perception)[2].enabled


def test_direction_change_must_persist_before_heading_is_updated():
    tracker = follow.PersonTracker(follow.SideConfig(heading_confirm_s=1.0))
    tracker.heading = 0.0
    tracker.time = 1.0
    tracker.velocity = (0.0, 1.0)
    tracker._update_heading(1.5)
    assert tracker.heading == 0.0
    tracker.velocity = (1.0, 0.0)  # 短い揺れは破棄する
    tracker._update_heading(2.0)
    tracker.velocity = (0.0, 1.0)
    tracker._update_heading(2.2)
    assert tracker.heading == 0.0
    tracker.time = 3.1
    tracker._update_heading(3.2)
    assert tracker.heading > 0.0


@pytest.fixture
def walker():
    link = Mock()
    link.obstacle_authority = "pc"
    link.posture.return_value = STANDING
    link.error_code.return_value = follow.CLASSIC   # もう ClassicWalk の Go2
    link.pose.return_value = (0.0, 0.0, 0.0)
    positions = Mock()
    positions.lidar_settings = None
    positions.measurement.return_value = (3.0, 0.0)
    positions.measurement_during_gap.return_value = None
    return follow.WalkToUwb(link, positions, side=follow.side_config({"FOLLOW_SIDE": "behind"}))


def test_beside_motion_caps_the_actual_diagonal_angle(walker):
    walker.side_cfg = follow.SideConfig(side=1, auto=False, diagonal_limit=math.radians(15))
    walker.person = Mock(place=(1.0, 0.0), heading=0.0, walking=True, velocity=(0.0, 0.0))
    walker.person.speed_along.return_value = 0.0
    velocity, _ = walker._steer_beside(1.0, 0.0, (0.9, 0.45, 0.0))
    assert velocity[0] > 0 and velocity[1] > 0
    assert math.atan2(velocity[1], velocity[0]) == pytest.approx(math.radians(15))


def test_walker_sends_ramped_moves_and_stops_when_uwb_is_lost(walker):
    owner = threading.Event()
    walker.start(owner)
    walker.halt.set()            # 自動の周期を止め、tick を手で回す
    walker.thread.join()
    walker.halt.clear()
    walker._tick(0.1)
    move = walker.link.send.call_args.args[0]
    assert move.api_id == follow.MOVE and move.parameter == {"x": 0.06, "y": 0.0, "z": 0.0}
    assert "追尾指令" in walker.status(owner)
    walker.positions.measurement.return_value = None
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0] == STOP
    assert "見失いました" in walker.status(owner)
    walker.link.send.reset_mock()
    walker._tick(0.1)            # 止まったままなら送り直さない
    walker.link.send.assert_not_called()
    assert walker.stop(owner)
    assert [args.args[0] for args in walker.link.send.call_args_list] == [STOP] * 3
    assert walker.status(owner) is None


def test_walker_follows_uwb_with_missing_or_blocked_lidar(walker):
    owner = threading.Event()
    walker.positions.obstacles.return_value = None
    walker.start(owner)
    walker.halt.set()
    walker.thread.join()
    walker.halt.clear()
    walker._tick(0.1)
    move = walker.link.send.call_args.args[0]
    assert move.api_id == follow.MOVE and move.parameter["x"] > 0

    walker.positions.obstacles.return_value = np.array([(0.6, y) for y in np.arange(-3, 3, 0.05)])
    walker._tick(0.1)
    move = walker.link.send.call_args.args[0]
    assert move.api_id == follow.MOVE and move.parameter["x"] > 0 and move.parameter["z"] == 0
    walker.positions.obstacles.assert_not_called()
    walker.link.reading.assert_not_called()
    assert walker.stop(owner)


def test_onboard_follow_leaves_obstacle_decisions_to_go2_and_stops_on_uwb_loss(walker):
    link, positions = walker.link, walker.positions
    link.obstacle_authority = "go2"
    positions.obstacles.return_value = None
    track = follow.WalkToUwb(link, positions)
    owner = threading.Event()
    track.start(owner)
    track.halt.set()
    track.thread.join()
    track.halt.clear()

    track._tick(0.1)
    move = link.send.call_args.args[0]
    assert move.api_id == follow.MOVE and move.parameter["x"] > 0
    positions.obstacles.assert_not_called()
    link.reading.assert_not_called()

    positions.measurement.return_value = None
    track._tick(0.1)
    assert link.send.call_args.args[0] == STOP
    assert track.stop(owner)


def test_enabled_lidar_stops_and_resumes_follow_without_changing_onboard_authority(walker):
    walker.link.obstacle_authority = "go2"
    walker.positions.lidar_settings = follow.FollowLidarSettings(
        enabled=True, min_height_cm=-25, max_height_cm=40)
    walker.positions.obstacles.return_value = np.empty((0, 2))
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].api_id == follow.MOVE

    angles = np.linspace(-math.pi / 2, math.pi / 2, 73)
    walker.positions.obstacles.return_value = 0.55 * np.column_stack([np.cos(angles), np.sin(angles)])
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0] == STOP
    assert "通れる方向が見つからない" in walker.message

    walker.positions.obstacles.return_value = None
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0] == STOP
    assert "受信できない" in walker.message

    walker.positions.obstacles.return_value = np.array([[0.55, 0.6]])
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].api_id == follow.MOVE
    assert walker.link.obstacle_authority == "go2"


def test_enabled_lidar_slows_high_speed_before_nearby_obstacle(walker):
    walker.positions.lidar_settings = follow.FollowLidarSettings(
        enabled=True, min_height_cm=-25, max_height_cm=40)
    walker.cfg = follow.WalkConfig(max_speed=2.0)
    walker.positions.measurement.return_value = (5.0, 0.0)
    walker.positions.obstacles.return_value = np.empty((0, 2))
    walker._tick(10.0)
    assert walker.velocity[0] == 2.0

    walker.positions.obstacles.return_value = np.array([[2.0, 0.0]])
    walker._tick(0.1)
    assert 0 < walker.velocity[0] < 1.3
    assert walker.velocity[1] == 0.0


def test_lidar_detour_preserves_forward_speed_when_lateral_component_is_small(walker):
    walker.positions.obstacles.return_value = np.array([[1.5, -0.38]])
    forward, lateral, turn = walker._route_around_lidar((1.0, 0.0, 0.0), 2.0, (0, 0, 0), 4.0, 0.0)
    assert forward > 0.8
    assert 0 < lateral <= walker.side_cfg.max_lateral
    assert turn == 0


def test_approaching_walking_person_slows_into_a_turn_instead_of_stopping(walker):
    walker.side_cfg = follow.SideConfig(auto=False, offset=1.0, lead=0.0, max_turn=0.6)
    walker.person.place = (2.0, 1.0)
    walker.person.heading = 0.0
    walker.person.walking = True
    walker.person.velocity = (1.0, 0.0)

    def approach(angle):
        velocity, _ = walker._steer_beside(2.0, 0.0, (0, 0, -math.radians(angle - 45)), update_person=False)
        return velocity

    assert 0 < approach(55)[0] < approach(45)[0]
    assert approach(90)[0] == pytest.approx(0.0)
    assert approach(55)[2] > 0


@pytest.mark.parametrize(("side", "box_y"), [("behind", 0.0), ("left", 0.35)])
def test_follow_detours_around_a_box_and_reaches_the_goal(walker, side, box_y):
    from tests.test_avoid import square

    walker = follow.WalkToUwb(walker.link, walker.positions, side=follow.side_config({"FOLLOW_SIDE": side}))
    walker.positions.lidar_settings = follow.FollowLidarSettings(
        enabled=True, min_height_cm=-25, max_height_cm=40)
    box_center = np.array([1.5, box_y])
    box = square(*box_center)
    remote = np.array([4.0, 0.0])
    position = np.zeros(2)
    yaw = 0.0
    detoured = False
    for _ in range(400):
        c, s = math.cos(yaw), math.sin(yaw)
        to_body = np.array([[c, -s], [s, c]])
        offset = (remote - position) @ to_body
        distance = np.linalg.norm(offset)
        bearing = math.atan2(offset[1], offset[0])
        walker.link.pose.return_value = (*position, yaw)
        walker.positions.measurement.return_value = (distance, bearing)
        walker.positions.obstacles.return_value = (box - position) @ to_body
        walker._tick(0.1)
        x, y, turn = walker.velocity
        detoured |= abs(y) > 0.01 and "回り込んでいます" in walker.message
        assert x >= 0
        position += 0.1 * (np.array([x, y]) @ to_body.T)
        yaw += 0.1 * turn
        gap_from_box = np.maximum(0.0, np.abs(position - box_center) - 0.225)
        assert np.linalg.norm(gap_from_box) > 0.30

    assert detoured
    assert walker.avoid_side == 0
    if side == "behind":
        assert np.linalg.norm(remote - position) <= walker.cfg.stop_distance + 0.02
    else:
        assert walker.waiting and np.linalg.norm(walker.goal - position) < walker.side_cfg.hold


def test_real_follow_refuses_to_start_when_onboard_avoidance_is_unavailable(monkeypatch):
    monkeypatch.setenv("SIM", "0")
    link = Mock()
    link.prepare_onboard_avoidance.side_effect = RuntimeError("本体の障害物回避が無効です")
    ros_link = Mock(return_value=link)
    run = Mock()
    monkeypatch.setattr(follow, "RosLink", ros_link)
    monkeypatch.setattr(follow.uvicorn, "run", run)
    monkeypatch.setenv("FOLLOW_VOICE", "0")   # 音声認識のモデルを読まない

    with pytest.raises(SystemExit, match="障害物回避が無効"):
        follow.main()
    assert ros_link.call_args.kwargs["obstacle_authority"] == "go2"
    assert ros_link.call_args.kwargs["subscribe_lidar"] is False
    link.prepare_onboard_avoidance.assert_called_once()
    link.close.assert_called_once_with(stop_times=0)
    run.assert_not_called()


def test_walker_refuses_without_uwb_and_reports_faults(walker):
    walker.positions.measurement.return_value = None
    with pytest.raises(RuntimeError, match="測位"):
        walker.start(threading.Event())
    walker.positions.measurement.return_value = (3.0, 0.0)
    owner = threading.Event()
    walker.start(owner)
    walker.link.posture.return_value = "LYING"
    walker.thread.join(timeout=2)
    with pytest.raises(RuntimeError, match="立たせて"):
        walker.status(owner)
    walker.link.send.assert_called_with(STOP)
    assert walker.stop(owner)


def test_stop_prevents_a_pending_move(walker):
    computing = threading.Event()
    release = threading.Event()
    sent_stop = threading.Event()

    def measurement():
        computing.set()
        release.wait(1)
        return 3.0, 0.0

    walker.positions.measurement.side_effect = [(3.0, 0.0), None]
    walker.start(threading.Event())
    walker.positions.measurement.side_effect = measurement
    walker.link.send.side_effect = lambda cmd: sent_stop.set() if cmd == STOP else None
    stopping = threading.Thread(target=walker.stop)
    try:
        assert computing.wait(1)
        stopping.start()
        assert sent_stop.wait(1)
    finally:
        release.set()
        if stopping.ident is not None:
            stopping.join(timeout=2)
        else:
            walker.stop()
    assert not stopping.is_alive()
    assert [args.args[0] for args in walker.link.send.call_args_list] == [STOP] * 3


def test_stop_rejects_start_from_an_older_connection(walker):
    stop_epoch = walker.stop_epoch
    walker.stop()
    with pytest.raises(RuntimeError, match="停止しています"):
        walker.start(threading.Event(), stop_epoch)
    assert walker.owner is None


def test_fails_when_rotating_without_progress(walker):
    walker.positions.measurement.return_value = (3.0, math.pi / 2)
    walker.turn_budget_used = follow.MAX_TURN_WITHOUT_PROGRESS
    walker.progress_distance = 3.0
    with pytest.raises(RuntimeError, match="1.5 周"):
        walker._tick(0.1)
    walker.link.send.assert_not_called()


def test_rotating_in_place_stops_only_after_one_and_a_half_turns(walker):
    walker.positions.measurement.return_value = (3.0, math.pi / 2)
    turned = 0.0
    with pytest.raises(RuntimeError, match="1.5 周"):
        for _ in range(1000):
            walker._tick(0.1)
            turned += abs(walker.velocity[2]) * 0.1
    assert turned >= math.radians(530)


def test_moving_resets_the_rotation_count(walker):
    walker.positions.measurement.return_value = (3.0, math.pi / 2)
    walker.turn_budget_used = follow.MAX_TURN_WITHOUT_PROGRESS - 0.01
    walker.progress_distance = 3.0
    walker.moved_from = (0.0, 0.0, 0.0)
    walker.link.pose.return_value = (0.5, 0.0, 0.0)    # 旋回しながらも 0.5 m 動いた
    walker._tick(0.1)
    assert walker.turn_budget_used == 0.0


def test_person_tracker_learns_the_walking_direction():
    tracker = follow.PersonTracker()
    for i in range(40):
        tracker.update(i * 0.1, (0.05 * i, 2.0 + 0.05 * i))   # 左斜め前へ 0.7 m/s
    assert tracker.heading == pytest.approx(math.pi / 4, abs=0.1)
    assert tracker.speed_along(math.pi / 4) == pytest.approx(math.hypot(0.5, 0.5), rel=0.15)
    assert tracker.speed_along(-3 * math.pi / 4) == 0.0


def test_side_config_from_env():
    assert follow.side_config({}) == follow.SideConfig()
    assert follow.side_config({"FOLLOW_SIDE": " "}) == follow.SideConfig()
    assert not follow.side_config({"FOLLOW_SIDE": "left"}).auto
    assert follow.side_config({"FOLLOW_SIDE": "right"}).side == -1
    assert follow.side_config({"FOLLOW_SIDE": "behind"}).side == 0
    with pytest.raises(ValueError):
        follow.side_config({"FOLLOW_SIDE": "front"})
    assert follow.side_config({}).lead == 0.4
    assert follow.side_config({"FOLLOW_LEAD": "0"}).lead == 0.0
    for bad in ("-0.1", "2", "abc", "nan"):
        with pytest.raises(ValueError):
            follow.side_config({"FOLLOW_LEAD": bad})


def _simulate(walker, monkeypatch, person_at, robot, seconds, on_tick=None, noise=None):
    """人を person_at(t) で動かし、Go2 を指令どおり動かす小さなシミュレーション。

    noise=(距離 [m], 方向 [rad]) なら、UWB の測定に正規分布の揺れを足す（実機の UWB の真似）。
    """
    import random
    rng = random.Random(1)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.now,
                                                       sleep=lambda s: None))
    state = list(robot)
    walker.link.pose.side_effect = lambda: tuple(state)

    def measure():
        px, py = person_at(clock.now - 100.0)
        dx, dy = px - state[0], py - state[1]
        bearing = math.atan2(dy, dx) - state[2]
        distance = math.hypot(dx, dy)
        if noise:
            distance += rng.gauss(0.0, noise[0])
            bearing += rng.gauss(0.0, noise[1])
        return distance, math.atan2(math.sin(bearing), math.cos(bearing))
    walker.positions.measurement.side_effect = measure
    closest = math.inf
    walker.turned = 0.0
    for _ in range(int(seconds / 0.1)):
        walker._tick(0.1)
        walker.turned += abs(walker.velocity[2]) * 0.1
        vx, vy, wz = walker.velocity
        c, s = math.cos(state[2]), math.sin(state[2])
        state[0] += (c * vx - s * vy) * 0.1
        state[1] += (s * vx + c * vy) * 0.1
        state[2] += wz * 0.1
        clock.now += 0.1
        px, py = person_at(clock.now - 100.0)
        closest = min(closest, math.hypot(px - state[0], py - state[1]))
    return state, closest


@pytest.mark.parametrize("side", [1, -1])
def test_walks_beside_a_person_walking_away(walker, monkeypatch, side):
    walker.side_cfg = follow.SideConfig(side=side, auto=False)
    walker.person = follow.PersonTracker(walker.side_cfg)
    # Go2 は人の 2 m 後ろ。人は +x へ 0.3 m/s で歩く。
    state, closest = _simulate(walker, monkeypatch, lambda t: (2.0 + 0.3 * t, 0.0), (0.0, 0.0, 0.0), 40.0)
    px = 2.0 + 0.3 * 40.0
    assert state[0] == pytest.approx(px + 0.4, abs=0.3)    # 人の横の、少し（0.4 m）前
    assert state[1] == pytest.approx(side * 1.0, abs=0.3)  # 選んだ側に 1 m 離れて
    assert abs(state[2]) < math.radians(15)               # 人と同じ向き
    assert closest > 0.6
    commands = [call.args[0] for call in walker.link.send.call_args_list]
    # 横歩き（Move の y）も使って位置を合わせる（回り込みが速くなり、向きは行き過ぎの戻しになった）
    assert any(command.api_id == follow.MOVE and command.parameter["y"] != 0
               for command in commands)
    assert ("左" if side > 0 else "右") + "横を歩いています" in walker.message


def test_waits_beside_a_person_who_stopped(walker, monkeypatch, caplog):
    walker = follow.WalkToUwb(walker.link, walker.positions, side=follow.side_config({}))
    with caplog.at_level("INFO", logger=follow.__name__):
        state, _ = _simulate(walker, monkeypatch, lambda t: (2.0 + 0.3 * min(t, 10.0), 0.0), (0.0, 0.0, 0.0), 40.0)
    assert state[0] == pytest.approx(5.4, abs=0.4) and state[1] == pytest.approx(1.0, abs=0.3)
    assert walker.velocity == (0.0, 0.0, 0.0)
    # 人の方（右）を向いて待つ
    to_person = math.atan2(0.0 - state[1], 5.0 - state[0])
    assert math.atan2(math.sin(state[2] - to_person), math.cos(state[2] - to_person)) == pytest.approx(
        0, abs=follow.SideConfig().face_person_deadband + 0.05)
    assert "人の方を向いて待っています" in walker.message
    assert caplog.text.count("利用者への向き直り: 旋回指令を送信しました") == 1
    assert "利用者への向き直り: 向き確認中。新しい旋回指令はありません" in caplog.text
    assert walker.goal_position() is None    # 追尾していなければ地図に出さない


def test_stand_uses_stand_up_then_balance_stand(walker, monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "stand",
                        SimpleNamespace(sequence=((STAND_UP, 0), (BALANCE_STAND, 0))))
    walker.link.posture.side_effect = [LYING, STANDING]
    assert walker.stand() == "Go2 が立ちました"
    assert [args.args[0].api_id for args in walker.link.send.call_args_list] == [STAND_UP, BALANCE_STAND]


def test_motion_telemetry_must_report_fresh_stationary_samples(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    pose = SimpleNamespace(position=[0, 0], imu_state=SimpleNamespace(rpy=[0, 0, 0]),
                           velocity=[0, 0, 0], yaw_speed=0.4, error_code=follow.CLASSIC)
    positions.on_pose(pose)
    assert not positions.stationary_after(0)
    pose.yaw_speed = 0
    clock.now = 0.1
    positions.on_pose(pose)
    clock.now = 0.45
    positions.on_pose(pose)
    assert positions.stationary_after(0)
    clock.now += follow.STATE_TIMEOUT + 0.1
    assert not positions.stationary_after(0)


def test_fake_uwb_measures_relative_to_go2_and_rejects_far_places():
    from sim.fake_uwb import UwbTag
    tag = UwbTag(noise_distance=0, noise_bearing=0)
    assert tag.measure((0, 0, 0)) is None
    tag.place_ahead((1, 1, math.pi / 2))
    assert tag.position == pytest.approx((1, 3))
    tag.place_ahead((0, 0, 0))   # すでに置いてあれば動かさない
    distance, bearing = tag.measure((1, 1, 0))
    assert distance == pytest.approx(2) and bearing == pytest.approx(math.pi / 2)
    with pytest.raises(ValueError):
        tag.place(100, 0)
    with pytest.raises(ValueError):
        tag.place(float("nan"), 0)


def test_fake_uwb_can_hold_measurement_error_across_samples_without_moving_the_tag():
    from sim.fake_uwb import UwbTag

    rng = Mock()
    rng.gauss.side_effect = [0.1, math.radians(10), 0.0, 0.0]
    tag = UwbTag(noise_distance=0.1, noise_bearing=math.radians(10), rng=rng, noise_correlation=0.9)
    tag.place(2.0, 0.0)
    assert tag.measure((0, 0, 0)) == pytest.approx((2.1, math.radians(10)))
    tag.place(2.0, 0.0)  # Gazebo は人が止まっていても同じ位置を送り続ける
    assert tag.measure((0, 0, 0)) == pytest.approx((2.09, math.radians(9)))
    assert tag.position == (2.0, 0.0)


def test_camera_overlays_are_served_with_the_frame_that_was_analyzed(walker):
    camera, vision = Mock(), Mock()
    camera.latest.return_value = (2.0, "image/png", b"newest")
    overlay = {"state": "still", "boxes": [[0.1, 0.1, 0.3, 0.8]], "selected": 0}
    vision.camera_overlay.return_value = (1.9, "image/png", b"processed"), overlay
    app = follow.create_follow_app(walker, 8810, walker.positions, camera=camera, vision=vision)
    client = TestClient(app, base_url=PAGE)

    plain = client.get("/api/camera")
    assert plain.content == b"newest" and "X-Video-Detections" not in plain.headers
    matched = client.get("/api/camera?detections=true")
    assert matched.content == b"processed"
    assert follow.json.loads(matched.headers["X-Video-Detections"]) == overlay

    vision.camera_overlay.return_value = None, {"state": "idle", "boxes": []}
    idle = client.get("/api/camera?detections=true")
    assert idle.content == b"newest" and not follow.json.loads(idle.headers["X-Video-Detections"])["boxes"]


def test_visual_motion_keeps_still_goal_during_uwb_drift_and_can_confirm_walking():
    tracker = follow.PersonTracker()
    tracker.update(0, (2.0, 0.0), 2.0)
    for i in range(1, 41):
        tracker.update(i / 10, (2.0, i / 20), 2.0, visual_velocity=(0.0, 0.0))
    assert not tracker.walking
    assert tracker.place == (2.0, 0.0)

    for i in range(41, 55):
        tracker.update(i / 10, (2.0, 2.0), 2.0, visual_velocity=(0.0, 0.5))
    assert tracker.walking
    assert tracker.heading == pytest.approx(math.pi / 2)


def test_positions_measurement_drops_stale_and_errors(monkeypatch):
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.pose = None
    positions.on_uwb(SimpleNamespace(distance_est=2, orientation_est=0.5, channel=0, error_state=0))
    assert positions.measurement() == pytest.approx((2, 0.5))
    clock.now += follow.UWB_FRESH_S + 0.1
    assert positions.measurement() is None
    positions.on_uwb(SimpleNamespace(distance_est=2, orientation_est=0.5, channel=0, error_state=3))
    assert positions.measurement() is None


def test_follow_bridges_short_uwb_dropouts_and_stops_at_deadline(walker, monkeypatch):
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(
        monotonic=lambda: clock.now, time=lambda: clock.now, sleep=lambda seconds: None))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.pose = (clock.now, (0.0, 0.0, 0.0))
    remote = SimpleNamespace(distance_est=3.0, orientation_est=0.0, channel=0, error_state=0)
    positions.on_uwb(remote)
    walker.positions = positions
    walker._tick(1.0)
    assert walker.velocity[0] > follow.UWB_GAP_MAX_SPEED

    clock.now = 5.6
    walker.link.pose.return_value = (0.25, 0.0, math.pi / 6)
    assert positions.measurement() is None
    assert positions.measurement_during_gap(walker.link.pose()) == pytest.approx((2.75, -math.pi / 6))
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].api_id == follow.MOVE
    assert 0.0 < walker.velocity[0] <= follow.UWB_GAP_MAX_SPEED
    assert "再受信" in walker.message

    remote.error_state = 3
    clock.now = 5.8
    positions.on_uwb(remote)
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].api_id == follow.MOVE

    clock.now = 6.01
    positions.on_uwb(remote)
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0] == STOP
    assert "見失いました" in walker.message

    remote.error_state = 0
    positions.pose = (clock.now, (0.25, 0.0, 0.0))
    walker.link.pose.return_value = positions.pose[1]
    positions.on_uwb(remote)
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0].api_id == follow.MOVE

    # The grace period still respects the LiDAR stop and requires fresh UWB to restart.
    positions.lidar_settings = follow.FollowLidarSettings(enabled=True, min_height_cm=-25, max_height_cm=40)
    clock.now = 6.1
    remote.error_state = 3
    positions.on_uwb(remote)
    walker._tick(0.1)
    assert walker.link.send.call_args.args[0] == STOP
    assert "LiDAR" in walker.message
    walker.link.send.reset_mock()
    walker._tick(0.1)
    walker.link.send.assert_not_called()


def test_simulation_endpoints():
    sim = Mock()
    sim.human = None
    sim.place.return_value = (1.0, 2.0)
    track = Mock()
    track.stand.return_value = "Go2 が立ちました"
    app = follow.create_follow_app(track, 8810, Mock(), sim=sim)
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    assert client.get("/api/config").json() == {"control": "own", "sim": True, "camera": False, "voice": False,
                                                   "fall": False, "watch": False}
    assert client.post("/api/sim/uwb", json={"x": 1, "y": 2}).json() == {"position": [1.0, 2.0]}
    sim.place.side_effect = ValueError("遠すぎます")
    assert client.post("/api/sim/uwb", json={"x": 99, "y": 0}).status_code == 400
    assert client.post("/api/sim/stand").status_code == 200
    real = TestClient(follow.create_follow_app(track, 8810, Mock()), base_url=PAGE, headers={"origin": PAGE})
    assert real.get("/api/config").json() == {"control": "own", "sim": False, "camera": False, "voice": False,
                                              "fall": False, "watch": False}
    assert real.get("/api/camera").status_code == 204
    assert real.post("/api/stand").json() == {"message": "Go2 が立ちました"}
    assert real.post("/api/sim/uwb", json={"x": 1, "y": 2}).status_code in (404, 405)


def test_gazebo_human_controls_accept_walk_circle_place_and_stop():
    from sim.human import human_command

    human = Mock()
    human.move_human.side_effect = human_command
    sim = follow.SimTools(Mock(), human)
    app = follow.create_follow_app(Mock(), 8810, Mock(), sim=sim)
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    assert client.get("/api/config").json()["sim_human"] is True
    path = "/api/sim/human"
    assert client.post(path, json={"cmd": "walk", "x": 1, "y": 2, "speed": 0.6}).json() == {
        "cmd": "walk", "x": 1.0, "y": 2.0, "speed": 0.6}
    assert client.post(path, json={"cmd": "walk", "x": 1, "y": 2, "speed": 4}).json()["speed"] == 4.0
    assert client.post(path, json={"cmd": "walk", "x": 1, "y": 2, "speed": -1}).status_code == 400
    assert client.post(path, json={"cmd": "circle", "x": 1, "y": 2}).json() == {
        "cmd": "circle", "x": 1.0, "y": 2.0, "speed": 1.3}
    assert client.post(path, json={"cmd": "circle", "x": 20, "y": 0}).status_code == 200
    assert client.post(path, json={"cmd": "circle", "x": 21, "y": 0}).status_code == 400
    assert client.post(path, json={"cmd": "stop"}).json() == {"cmd": "stop"}
    assert client.post("/api/sim/uwb", json={"x": 2, "y": 3}).json() == {"position": [2.0, 3.0]}


def test_gazebo_human_walks_to_circle_and_keeps_lapping_at_configured_speed():
    from sim.human import CIRCLE_RADIUS, circle_step

    center = (3.0, 1.0)
    speed = 1.3
    pose = circle_step((3.0, 1.0, 0.0), center, speed, 1.0)
    assert pose == pytest.approx((4.3, 1.0, 0.0))
    pose = circle_step(pose, center, speed, CIRCLE_RADIUS / speed)
    assert pose[:2] == pytest.approx((13.0, 1.0))
    quarter_lap = math.pi * CIRCLE_RADIUS / (2 * speed)
    pose = circle_step(pose, center, speed, quarter_lap)
    assert pose == pytest.approx((3.0, 11.0, math.pi))
    for _ in range(8):
        pose = circle_step(pose, center, speed, quarter_lap)
    assert pose == pytest.approx((3.0, 11.0, math.pi))


def test_spinning_link_keeps_receiving_and_reports_background_errors():
    link = Mock()
    received = threading.Event()
    link.spin_once.side_effect = lambda: received.set()
    spinning = follow.SpinningLink(link, period=0.01)
    try:
        assert received.wait(1)               # 誰も呼ばなくても受信を処理する
        assert spinning.posture is link.posture
        link.spin_once.side_effect = RuntimeError("別の送り手")
        for _ in range(100):
            if spinning._error is not None:
                break
            threading.Event().wait(0.01)
        link.spin_once.side_effect = None
        with pytest.raises(RuntimeError, match="別の送り手"):
            spinning.spin_once()
    finally:
        spinning.close()
    spinning.spin_once()                       # 伝えた異常は消える


def test_lidar_snapshot_in_robot_coordinates_with_nearest_and_front_free(monkeypatch):
    from tests.test_avoid import square
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.pose = None   # 点群はオドメトリが途切れていても表示できる
    positions.uwb = None
    positions.perception = PerceptionConfig()
    settings = follow.FollowLidarSettings(min_height_cm=-25, max_height_cm=40)
    positions.lidar_settings = settings
    points = square(2.0, 0.0)
    tall = np.column_stack([points, np.full(len(points), 0.8)])   # 判定より上の点も表示には出る
    positions.cloud = follow.FollowCloud(clock.now, points, tall, settings)
    obstacles = positions.snapshot()["obstacles"]
    assert obstacles["front_free"] == pytest.approx(2.0 - 0.225 - 0.35)
    assert obstacles["nearest"] == pytest.approx(1.775, abs=0.01)
    assert obstacles["nearest_bearing"] == pytest.approx(0, abs=0.03)
    np.testing.assert_allclose(obstacles["points"], tall, atol=0.0051)
    assert obstacles["band"] == [PerceptionConfig().z_min, PerceptionConfig().z_max]
    positions.cloud = follow.FollowCloud(clock.now, np.empty((0, 2)), np.empty((0, 3)), settings)
    assert positions.snapshot()["obstacles"] == {
        "points": [], "cells": [], "cell_size": 0.05, "band": [PerceptionConfig().z_min, PerceptionConfig().z_max],
        "nearest": None, "nearest_bearing": None, "front_free": None}
    clock.now += 1
    assert positions.snapshot()["obstacles"] is None


def test_lidar_map_keeps_cells_fixed_as_go2_moves_and_expires_them(monkeypatch):
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock.now))
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.uwb = None
    positions.perception = PerceptionConfig(lidar_x=0, lidar_z=0)
    positions.lidar_settings = follow.default_lidar_settings(positions.perception)
    scan = np.array([[1.0, 0.0, 0.1], [1.0, 0.0, 0.9]])
    monkeypatch.setattr(follow.point_cloud2, "read_points", lambda *a, **kw: dict(zip("xyz", scan.T)))
    positions.pose = (clock.now, (0.0, 0.0, 0.0))
    positions.on_cloud(None)
    np.testing.assert_allclose(positions.obstacles(), [[1.0, 0.0]])

    # It leaves the height band in the current scan. The old cell remains in the map,
    # even after translating and rotating the body frame.
    scan = scan[1:]
    clock.now = 5.4
    positions.pose = (clock.now, (0.2, 0.0, math.pi / 2))
    positions.on_cloud(None)
    np.testing.assert_allclose(positions.obstacles(), [[0.0, -0.8]], atol=1e-8)
    track = Mock(spec=follow.WalkToUwb)
    track.plan.return_value = track.goal_position.return_value = None
    app = follow.create_follow_app(track, 8810, positions)
    position = next(route.endpoint for route in app.routes if route.path == "/api/position")
    assert json.loads(position().body)["obstacles"]["cells"] == [[0.0, -0.8]]

    for stamp in (5.8, 6.2):
        clock.now = stamp
        positions.pose = (clock.now, (0.2, 0.0, math.pi / 2))
        positions.on_cloud(None)
    assert positions.obstacles().shape == (0, 2)
    assert positions.obstacle_snapshot()["cells"] == []

    clock.now = 6.8
    assert positions.obstacles() is None
    assert positions.obstacle_snapshot() is None


def test_lidar_web_settings_apply_to_the_next_cloud(walker, monkeypatch):
    positions = follow.FollowPositions.__new__(follow.FollowPositions)
    positions.pose = None
    positions.perception = PerceptionConfig(lidar_x=0, lidar_z=0)
    defaults = follow.FollowLidarSettings(min_height_cm=-25, max_height_cm=40)
    positions.lidar_defaults = positions.lidar_settings = defaults
    xyz = np.array([[0.45, 0.25, 0.10], [0.7, 0, -0.20], [0.8, 0, 0.45], [0.9, 0, 0.10]])
    monkeypatch.setattr(follow.point_cloud2, "read_points", lambda *a, **kw: dict(zip("xyz", xyz.T)))
    positions.on_cloud(None)
    assert len(positions.obstacles()) == 3

    app = follow.create_follow_app(walker, 8810, positions)
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    path = "/api/lidar-settings"
    settings = client.get(path).json()["settings"]
    settings.update(enabled=True, x_cm=10, y_cm=5, min_height_cm=0, max_height_cm=30, ignore_radius_cm=65)
    assert client.put(path, json={**settings, "min_height_cm": 31}).status_code == 422
    walker.owner = threading.Event()
    assert client.put(path, json=settings).status_code == 409
    walker.owner = None
    assert client.put(path, json=settings).json() == settings
    assert positions.obstacles() is None  # Never use a cloud processed with the old settings.
    positions.on_cloud(None)
    np.testing.assert_allclose(positions.obstacles(), [[1.0, 0.05]])
    np.testing.assert_allclose(positions.obstacle_snapshot()["points"], [[0.9, 0.05, 0.45], [1.0, 0.05, 0.10]])
    assert client.get(path).json()["defaults"] == defaults.model_dump()


def test_walker_reports_its_heading_for_the_map(walker):
    walker.link.pose.return_value = (0.0, 0.0, 1.0)
    walker.walking = True
    assert walker.plan() is None
    walker.owner = threading.Event()
    walker._steer(3.0, 0.3)
    assert walker.plan() == pytest.approx(1.3)
    walker._steer(0.5, 0.0)
    assert walker.plan() is None


def test_walks_on_again_when_the_person_resumes(walker, monkeypatch):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    # 10 秒歩いて 10 秒止まり、また +x へ歩く
    path = lambda t: (2.0 + 0.3 * (min(t, 10.0) + max(0.0, t - 20.0)), 0.0)
    state, closest = _simulate(walker, monkeypatch, path, (0.0, 0.0, 0.0), 60.0)
    assert not walker.waiting
    assert state[1] == pytest.approx(1.0, abs=0.3) and abs(state[2]) < math.radians(15)
    assert closest > 0.6


@pytest.mark.parametrize("text, intent", [
    ("止まって", follow.VOICE_STOP), ("待て！", follow.VOICE_STOP), ("まって", follow.VOICE_STOP),
    ("ストップ", follow.VOICE_STOP), ("おすわり", follow.VOICE_STOP), ("ｽﾄｯﾌﾟ", follow.VOICE_STOP),
    ("止まって、こっち来て", follow.VOICE_STOP),          # 両方あれば止める
    ("ちょっと休憩", follow.VOICE_STOP), ("休もうか", follow.VOICE_STOP), ("今日はおしまい", follow.VOICE_STOP),
    ("さあ歩こう", follow.VOICE_COME), ("出発", follow.VOICE_COME), ("行くよ", follow.VOICE_COME),
    ("動いて", follow.VOICE_COME), ("こっち来て。", follow.VOICE_COME), ("こっちきて", follow.VOICE_COME),
    ("こっちに来て", follow.VOICE_COME), ("おいで", follow.VOICE_COME), ("ついてきて", follow.VOICE_COME),
    ("", None), ("こんにちは", None), ("動かないで", None),
    ("ちょっと休憩しようか", follow.VOICE_STOP),
    ("意見がまとまって", None), ("まとめて", None), ("まとめて止まって", follow.VOICE_STOP),   # NOT_STOP
    ("今日は天気がいいので公園まで行こうと思うんだけど", None),   # 長い会話は指示とみなさない
])
def test_voice_intent(text, intent):
    assert follow.voice_intent(text) == intent


def test_sit_only_from_standing_and_waits_for_sitting(walker, monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "sit", SimpleNamespace(sequence=((SIT, 0),)))
    walker.link.posture.side_effect = [STANDING, SITTING]
    assert walker.sit() == "Go2 が座りました"
    assert walker.link.send.call_args.args[0].api_id == SIT
    walker.link.posture.side_effect = None
    walker.link.posture.return_value = SITTING
    walker.link.send.reset_mock()
    assert walker.sit() == "Go2 は座っています"
    walker.link.send.assert_not_called()
    walker.owner = threading.Event()
    with pytest.raises(RuntimeError, match="追尾"):
        walker.sit()


def test_stand_rises_from_sitting(walker, monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "rise_sit", SimpleNamespace(sequence=((RISE_SIT, 0),)))
    walker.link.error_code.side_effect = [1007, follow.CLASSIC]   # 座っている → 立って ClassicWalk
    walker.link.posture.side_effect = [SITTING, STANDING]
    assert walker.stand() == "Go2 が立ちました"
    assert [args.args[0].api_id for args in walker.link.send.call_args_list] == [RISE_SIT]


def test_voice_endpoint_stops_and_sits_or_stands(caplog):
    track = Mock()
    track.owner = None
    track.sit.return_value = "Go2 が座りました"
    track.stand.return_value = "Go2 が立ちました"
    heard = SimpleNamespace(text="止まって")
    app = follow.create_follow_app(track, 8810, Mock(), transcribe=lambda audio: heard.text)
    client = TestClient(app, base_url=PAGE, headers={"origin": PAGE})
    assert client.get("/api/config").json()["voice"] is True

    with caplog.at_level("INFO", logger=follow.__name__):
        result = client.post("/api/voice", content=b"audio").json()
    assert "音声操作: Go2 の停止を確認しました" in caplog.text
    assert "音声操作: Go2 が座りました" in caplog.text
    assert result == {"text": "止まって", "intent": "stop", "message": "Go2 が座りました"}
    track.stop.assert_called_once_with(confirm=True)
    track.sit.assert_called_once()

    heard.text = "こっち来て"
    assert client.post("/api/voice", content=b"audio").json()["message"] == "Go2 が立ちました"
    track.owner = threading.Event()                       # 追尾中なら立たせ直さない
    assert client.post("/api/voice", content=b"audio").json()["message"] == "もう追尾しています"
    assert track.stand.call_count == 1

    heard.text = "こんにちは"
    result = client.post("/api/voice", content=b"audio").json()
    assert result["intent"] is None and "追尾の指示ではありません" in result["message"]

    heard.text = "止まって"
    track.stop.side_effect = RuntimeError(follow.STOP_UNCONFIRMED)
    response = client.post("/api/voice", content=b"audio")
    assert response.status_code == 409 and response.json()["message"] == follow.STOP_UNCONFIRMED

    no_voice = TestClient(follow.create_follow_app(track, 8810, Mock()), base_url=PAGE, headers={"origin": PAGE})
    assert no_voice.post("/api/voice", content=b"audio").status_code == 503


def test_lie_down_from_standing_or_sitting(walker, monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "lie_down", SimpleNamespace(sequence=((STAND_DOWN, 0),)))
    monkeypatch.setitem(follow.ACTIONS, "rise_sit", SimpleNamespace(sequence=((RISE_SIT, 0),)))
    walker.link.posture.side_effect = [STANDING, LYING]
    assert walker.lie_down() == "Go2 が伏せました"
    walker.link.posture.side_effect = [SITTING, LYING]
    assert walker.lie_down() == "Go2 が伏せました"
    assert [a.args[0].api_id for a in walker.link.send.call_args_list] == [STAND_DOWN, RISE_SIT, STAND_DOWN]
    walker.link.posture.side_effect = None
    walker.link.posture.return_value = LYING
    assert walker.lie_down() == "Go2 は伏せています"


def test_lie_down_from_sitting_skips_classic_walk(walker, monkeypatch):
    to_classic = ((follow.CLASSIC_WALK, 0),)
    monkeypatch.setattr(follow, "TO_CLASSIC", to_classic)
    monkeypatch.setitem(follow.ACTIONS, "lie_down", SimpleNamespace(sequence=((STAND_DOWN, 0),)))
    monkeypatch.setitem(follow.ACTIONS, "rise_sit", SimpleNamespace(sequence=((RISE_SIT, 0),) + to_classic))
    walker.link.posture.side_effect = [SITTING, LYING]
    assert walker.lie_down() == "Go2 が伏せました"
    assert [a.args[0].api_id for a in walker.link.send.call_args_list] == [RISE_SIT, STAND_DOWN]


def test_sit_button_stands_from_lying_and_checks_before_sitting(walker, monkeypatch):
    monkeypatch.setitem(follow.ACTIONS, "stand", SimpleNamespace(sequence=((STAND_UP, 0),) + follow.TO_CLASSIC))
    monkeypatch.setitem(follow.ACTIONS, "sit", SimpleNamespace(sequence=((SIT, 0),)))
    walker.link.posture.side_effect = [LYING, STANDING, SITTING]
    client = TestClient(follow.create_follow_app(walker, 8810, walker.positions), base_url=PAGE, headers={"origin": PAGE})
    assert client.post("/api/sit").json() == {"message": "Go2 が座りました"}
    assert [a.args[0].api_id for a in walker.link.send.call_args_list] == [STAND_UP, SIT]

    walker.link.send.reset_mock()
    walker.link.posture.side_effect = [LYING, LYING]
    assert client.post("/api/sit").status_code == 409
    assert [a.args[0].api_id for a in walker.link.send.call_args_list] == [STAND_UP]


def test_posture_buttons_refuse_to_move_during_tracking(walker):
    client = TestClient(follow.create_follow_app(walker, 8810, walker.positions), base_url=PAGE, headers={"origin": PAGE})
    walker.owner = threading.Event()
    for action in ("stand", "lie-down", "sit"):
        assert client.post(f"/api/{action}").status_code == 409
    walker.link.send.assert_not_called()


def test_rest_endpoint_stops_then_lies_down(caplog):
    track = Mock()
    track.lie_down.return_value = "Go2 が伏せました"
    client = TestClient(follow.create_follow_app(track, 8810, Mock()), base_url=PAGE, headers={"origin": PAGE})
    with caplog.at_level("INFO", logger=follow.__name__):
        assert client.post("/api/rest").json() == {"message": "Go2 が伏せました"}
    track.stop.assert_called_once_with(confirm=True)
    assert "画面操作「止まる」: Go2 の停止を確認しました" in caplog.text
    assert "画面操作「止まる」: Go2 が伏せました" in caplog.text
    track.lie_down.side_effect = RuntimeError("Go2 が伏せたことを確認できません")
    response = client.post("/api/rest")
    assert response.status_code == 409 and response.json()["message"].startswith("止まりました。")
    track.stop.side_effect = RuntimeError(follow.STOP_UNCONFIRMED)
    response = client.post("/api/rest")
    assert response.status_code == 503 and response.json()["message"] == follow.STOP_UNCONFIRMED
    assert track.lie_down.call_count == 2      # 止まったことを確かめられなければ伏せない


@pytest.mark.parametrize("start_y, side", [(-1.5, -1), (1.5, 1)])
def test_takes_the_nearer_side(walker, monkeypatch, start_y, side):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    # Go2 は人の斜め後ろ。人は +x へ歩く。近い側に並び、人の前を横切らない。
    path = lambda t: (2.0 + 0.3 * t, 0.0)
    crossed = []
    walker_tick = walker._tick

    def tick(dt):
        walker_tick(dt)
        crossed.append(walker.beside_side)
    walker._tick = tick
    state, closest = _simulate(walker, monkeypatch, path, (0.0, start_y, 0.0), 40.0)
    assert set(crossed) == {side}
    assert state[1] == pytest.approx(side * 1.0, abs=0.3)
    assert closest > 0.6


def test_keeps_its_side_when_the_person_turns_back(walker, monkeypatch):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    # 人は +x へ 15 秒歩いてから引き返す。Go2 は人のまわりを回らず、同じ側（地面の上で）に居続ける。
    path = lambda t: (2.0 + 0.3 * min(t, 15.0) - 0.3 * max(0.0, t - 15.0), 0.0)
    state, closest = _simulate(walker, monkeypatch, path, (0.0, -1.5, 0.0), 40.0)
    assert state[1] < -0.5            # 地面の上では、ずっと人の -y 側
    assert walker.beside_side == 1     # 引き返した人から見ると左
    assert closest > 0.6


NOISY_UWB = (0.1, math.radians(10))   # 実機で見た揺れの大きさの見当（2 m 先で横に 35 cm ほど）


def test_a_still_person_with_a_noisy_uwb_does_not_keep_the_go2_turning(walker, monkeypatch):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    # 人は (2, 0) に立ったまま。UWB の位置だけが揺れる。
    state, closest = _simulate(walker, monkeypatch, lambda t: (2.0, 0.0), (0.0, 0.0, 0.0), 60.0,
                               noise=NOISY_UWB)
    assert not walker.person.walking
    assert walker.person.heading is None                 # 揺れを「歩いた」と取り違えない
    assert walker.waiting                                # 横に着いて、人の方を向いて待っている
    assert walker.turned < math.radians(400)            # 回り続けない（着くまでの旋回だけ）
    assert closest > 0.6


@pytest.mark.parametrize("speed", [0.2, 0.4])    # 高齢者のとてもゆっくりな歩き・ゆっくりな歩き [m/s]
def test_follows_beside_a_walking_person_with_a_noisy_uwb(walker, monkeypatch, speed):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    ahead = []
    walker_tick = walker._tick

    def tick(dt):
        walker_tick(dt)
        ahead.append(walker.link.pose()[0] - (2.0 + speed * 0.1 * len(ahead)))
    walker._tick = tick
    state, closest = _simulate(walker, monkeypatch, lambda t: (2.0 + speed * t, 0.0), (0.0, -0.5, 0.0), 40.0,
                               noise=NOISY_UWB)
    assert walker.person.heading == pytest.approx(0.0, abs=math.radians(20))
    # 人の横の少し前に並んで。0.2 m/s は歩いているとみなす速さ（0.15 m/s）に近く、揺れで止まったり
    # 歩いたりするので、最後の瞬間ではなく最後の 10 秒の平均で見る。
    assert sum(ahead[-100:]) / 100 == pytest.approx(0.4, abs=0.6)
    assert abs(abs(state[1]) - 1.0) < 0.4
    # 人と同じ向き。最後の瞬間の向きは UWB の揺れで数度動く（0.2 m/s で 23〜25° ほど）。
    assert abs(state[2]) < math.radians(30)
    assert closest > 0.6


def _noisy_side_walk(cfg, speed, seed, standing=30.0, seconds=8.0):
    """Go2 は人の横 (0.4, 1.0) で待ち、人は standing 秒立ってから +x へ speed [m/s] で歩く。
    UWB は実機の見当の揺れ（NOISY_UWB）。歩き出しから歩いていると判断するまでの秒数を返す。"""
    import random
    rng = random.Random(seed)
    tracker = follow.PersonTracker(cfg)
    for i in range(int((standing + seconds) / 0.1)):
        t = i * 0.1
        dx, dy = speed * max(0.0, t - standing) - 0.4, -1.0
        distance = math.hypot(dx, dy) + rng.gauss(0.0, NOISY_UWB[0])
        bearing = math.atan2(dy, dx) + rng.gauss(0.0, NOISY_UWB[1])
        tracker.update(t, (0.4 + distance * math.cos(bearing), 1.0 + distance * math.sin(bearing)), distance)
        if t < standing:
            assert not tracker.walking            # 立っている間の揺れを歩き出しと取り違えない
        elif tracker.walking:
            return t - standing, tracker
    return math.inf, tracker


@pytest.mark.parametrize("speed, sooner", [(0.5, 0.3), (0.8, 0.7)])
def test_person_tracker_notices_a_start_sooner(speed, sooner):
    slow = [_noisy_side_walk(follow.SideConfig(start_distance=0), speed, seed)[0] for seed in range(10)]
    fast = []
    for seed in range(10):
        delay, tracker = _noisy_side_walk(follow.SideConfig(), speed, seed)
        fast.append(delay)
        assert delay <= slow[seed] + 1e-6                                    # 遅くはならない
        assert tracker.heading == pytest.approx(0.0, abs=math.radians(30))   # 歩き出した向きも分かる
    assert sum(fast) / 10 < sum(slow) / 10 - sooner  # 平均でこれだけ早く気づく [s]


def test_person_tracker_cancels_a_start_that_does_not_continue():
    tracker = follow.PersonTracker()
    t = 0.0
    for _ in range(30):                     # (0, 0) に 3 秒立つ
        tracker.update(t, (0.0, 0.0), 1.0)
        t += 0.1
    for _ in range(40):                     # 半歩（0.4 m）出て、そこで止まる
        tracker.update(t, (0.4, 0.0), 1.0)
        t += 0.1
        if tracker.walking:
            break
    assert tracker.walking                   # いったんは歩き出したとみなす
    for _ in range(40):
        tracker.update(t, (0.4, 0.0), 1.0)
        t += 0.1
    assert not tracker.walking               # 動き続けなければ取り消す


def test_person_tracker_does_not_restart_right_after_stopping():
    import random
    rng = random.Random(4)
    tracker = follow.PersonTracker()
    stopped = False
    for i in range(600):     # 30 秒立つ → 0.8 m/s で 10 秒歩く → 20 秒立つ
        t = i * 0.1
        x = 0.8 * min(max(0.0, t - 30.0), 10.0)
        tracker.update(t, (x + rng.gauss(0, 0.1), rng.gauss(0, 0.1)), 1.1)
        if t > 40.0:
            assert not (stopped and tracker.walking)   # 止まった後に、また歩き出したと取り違えない
            stopped = stopped or not tracker.walking
    assert stopped


def _speeds_by_phase(walker, monkeypatch, path, robot, seconds, noise=None):
    """(並走中の前進の速さ, 回り込み中の前進の速さ) の一覧。"""
    beside, approach = [], []
    walker_tick = walker._tick

    def tick(dt):
        walker_tick(dt)
        (beside if walker.beside else approach).append(walker.velocity[0])
    walker._tick = tick
    _simulate(walker, monkeypatch, path, robot, seconds, noise=noise)
    return beside, approach


@pytest.mark.parametrize("speed", [0.3, 0.6])
def test_beside_speed_is_the_person_speed_plus_a_margin(walker, monkeypatch, speed):
    walker.side_cfg = follow.SideConfig(max_speed=2.0, speed_margin=0.3, acc=5.0)
    walker.person = follow.PersonTracker(walker.side_cfg)
    # 並走中は、上限が大きくても、人の速さ + 0.3 m/s より速く歩かない。
    beside, _ = _speeds_by_phase(walker, monkeypatch, lambda t: (2.0 + speed * t, 0.0), (0.0, -0.5, 0.0), 30.0)
    assert beside and max(beside) <= speed + 0.3 + 0.05


def test_beside_speed_never_exceeds_max_speed(walker, monkeypatch):
    walker.side_cfg = follow.SideConfig(max_speed=0.4, speed_margin=1.0, acc=5.0)
    walker.person = follow.PersonTracker(walker.side_cfg)
    beside, _ = _speeds_by_phase(walker, monkeypatch, lambda t: (2.0 + 0.3 * t, 0.0), (0.0, -0.5, 0.0), 30.0)
    assert beside and max(beside) <= 0.4 + 1e-9


def test_hurries_to_the_side_faster_than_walking_beside(walker, monkeypatch):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    # 人は 6 m 先を 1.0 m/s で歩く。回り込みは並走の上限（1.2 m/s）より速く、1.5 m/s まで出して追いつく。
    beside, approach = _speeds_by_phase(walker, monkeypatch, lambda t: (6.0 + 1.0 * t, 0.0), (0.0, -0.5, 0.0), 40.0)
    assert max(approach) == pytest.approx(walker.side_cfg.approach_max_speed)
    assert max(beside) <= walker.side_cfg.max_speed + 1e-9
    assert walker.beside


@pytest.mark.parametrize("noise", [None, NOISY_UWB])
def test_walks_beside_a_healthy_older_person_and_waits_when_they_stop(walker, monkeypatch, noise):
    walker.side_cfg = follow.SideConfig()
    walker.person = follow.PersonTracker(walker.side_cfg)
    path = lambda t: (2.0 + 1.0 * min(t, 25.0), 0.0)     # 元気な高齢者の 1.0 m/s で 25 秒歩いて止まる
    positions = []
    walker_tick = walker._tick

    def tick(dt):
        walker_tick(dt)
        positions.append((walker.link.pose(), walker.beside))
    walker._tick = tick
    state, closest = _simulate(walker, monkeypatch, path, (0.0, -0.5, 0.0), 40.0, noise=noise)
    walking = positions[170:250]                           # 止まる前の 8 秒
    assert all(beside for _, beside in walking)            # 並走している
    for k, (pose, _) in enumerate(walking, start=170):
        px = 2.0 + 1.0 * min(k * 0.1, 25.0)
        assert pose[0] - px == pytest.approx(0.4, abs=0.5)     # 人の横の少し前
        assert abs(pose[1]) == pytest.approx(1.0, abs=0.3)
    assert walker.waiting and walker.velocity == (0.0, 0.0, 0.0)   # 止まった人のそばで待つ
    assert 0.0 < state[0] - 27.0 < 0.4 + walker.side_cfg.wait_ahead
    assert closest > 0.6


def test_saved_follow_settings_without_newer_fields_use_startup_defaults(tmp_path):
    store = follow.FollowSettingsStore(tmp_path / "real.json")
    values = follow.follow_settings(follow.WalkConfig(), follow.SideConfig())
    for name in ("speed_margin", "approach_max_speed", "wait_ahead", "start_distance", "start_window_s",
                 "start_confirm_s"):
        del values["side"][name]                 # 以前のバージョンで保存したファイル
    values["side"]["max_speed"] = 0.5
    store.save("follow", values)
    _, side, _ = follow.load_follow_defaults(store, follow.SideConfig(), PerceptionConfig())
    assert side.max_speed == 0.5
    assert side.speed_margin == follow.SideConfig().speed_margin


def test_person_tracker_holds_its_place_while_the_person_stands():
    import random
    rng = random.Random(2)
    tracker = follow.PersonTracker()
    places = set()
    for i in range(300):     # 30 秒、(2, 0) に立ったまま。測定は ±0.15 m ほど揺れる
        tracker.update(i * 0.1, (2.0 + rng.gauss(0, 0.15), rng.gauss(0, 0.15)))
        places.add(tracker.place)
    assert not tracker.walking and tracker.heading is None
    assert len(places) <= 3                       # 目標の基準の位置はほとんど動かない
    assert math.hypot(tracker.place[0] - 2.0, tracker.place[1]) < 0.3
