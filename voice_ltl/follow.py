"""UWB リモコン追尾の専用ページ。通常の動作指示は扱わない。

UWB の測距と方位を購読し、進む方向と速度を計算して Go2 に送る。
シミュレーション（SIM=1）では、にせ UWB リモコン（sim.fake_uwb）を同じプロセスで動かし、
ページの地図をクリック・ドラッグしてリモコンを動かせる。
"""

import asyncio
import logging
import math
import os
import threading
import time
import unicodedata
from contextlib import closing
from dataclasses import dataclass, replace

import numpy as np
import rclpy
import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response as HttpResponse
from fastapi.staticfiles import StaticFiles
from rclpy.executors import SingleThreadedExecutor
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import PointCloud2
from sensor_msgs_py import point_cloud2
from starlette.concurrency import run_in_threadpool
from unitree_go.msg import SportModeState, UwbState

from go2_nl_control.actions import ACTIONS, LYING, MOVE, SITTING, STANDING
from go2_nl_control.executor import STOP, Command
from go2_nl_control.supervisor import SENSOR_LOST
from voice_ltl.camera import SimCamera, VideoHubCamera
from voice_ltl.avoid import AvoidConfig, choose_heading, free_length, obstacle_points
from voice_ltl.perception_config import perception_config
from voice_ltl.ros_link import LIDAR_TOPIC, STATE_TIMEOUT, STATE_TOPIC, RosLink
from voice_ltl.server import (MAX_AUDIO_BYTES, STATIC, LocalOnly, listen_address, sim_mode, ui_port,
                              wait_ready_seconds)
from voice_ltl.session import STAND_LOCK

UWB_STATE_TOPIC = "/uwbstate"
UWB_STATE_TIMEOUT = 1.0
HEARTBEAT_TIMEOUT = 3.0
STOPPED = "この画面からの追尾は停止しています"
STOP_FAILED = "Go2 に停止指令を送れません。純正リモコンで非常停止してください"
STOP_UNCONFIRMED = "Go2 の停止を確認できません。純正リモコンで非常停止してください"
STOP_CONFIRM_S = 0.3
MAX_TURN_WITHOUT_PROGRESS = math.radians(540)  # 進めないまま回ってよい角度（1.5 周）
TURN_PROGRESS_M = 0.15   # 目標までの距離がこれだけ縮んだら、回った量を数え直す [m]
MOVED_PROGRESS_M = 0.3   # Go2 がこれだけ動いても、回った量を数え直す [m]
UWB_FRESH_S = 0.5     # 自前の制御は、これより古い UWB の測定では動かない [s]
CLOUD_FRESH_S = 0.5   # これより古い点群では、よける向きを選ばない [s]
MAP_GRID = 0.1        # 地図に出す点の間引きの格子 [m]
MAP_MAX_POINTS = 3000  # 地図に出す点の数の上限
CONTROL_PERIOD = 0.1  # 自前の制御が Move を送る間隔 [s]（Move は 1 秒で切れる）
log = logging.getLogger(__name__)


# 音声の指示。書き起こしを NFKC にし、空白と句読点を除いてから、言葉が含まれるかで決める。
# 止める言葉を先に調べる（「止まって、こっち来て」のように両方あれば止める）。
VOICE_STOP = "stop"    # 追尾を止めて座る
VOICE_COME = "come"    # 立って追尾を始める
VOICE_MAX_CHARS = 15   # これより長い文は指示とみなさない（会話を拾って動かないように）
STOP_PHRASES = ("止まって", "止まれ", "とまって", "とまれ", "止まろう", "とまろう", "停止", "ストップ", "stop",
                "待て", "待って", "まて", "まって", "やめて", "おすわり", "お座り", "座って", "すわって",
                "休憩", "きゅうけい", "休もう", "やすもう", "一休み", "ひとやすみ", "おしまい", "終わり", "おわり")
COME_PHRASES = ("動いて", "うごいて", "こっち来て", "こっちきて", "こっちに来て", "こっちにきて",
                "来て", "おいで", "ついてきて", "ついて来て", "付いてきて", "付いて来て",
                "追いかけて", "追尾開始", "スタート", "行こう", "いこう", "行くよ", "いくよ",
                "歩こう", "あるこう", "歩くよ", "あるくよ", "出発", "しゅっぱつ")


def voice_intent(text):
    """書き起こした文から VOICE_STOP・VOICE_COME・None（追尾の指示ではない）を決める。"""
    t = "".join(ch for ch in unicodedata.normalize("NFKC", text).lower()
                if not (ch.isspace() or unicodedata.category(ch)[0] in "PSZ"))
    if not t or len(t) > VOICE_MAX_CHARS:
        return None
    if any(word in t for word in STOP_PHRASES):
        return VOICE_STOP
    if any(word in t for word in COME_PHRASES):
        return VOICE_COME
    return None


def check_robot_state(link):
    link.spin_once()
    if not link.state_fresh(time.time()):
        raise RuntimeError("Go2 の状態が届いていません")


def check_robot(link):
    check_robot_state(link)
    if link.posture() != STANDING:
        raise RuntimeError("Go2 を立たせてから追尾を開始してください")


class FollowPositions:
    """追尾開始前にも見られる、位置表示専用の購読。"""

    fake = None   # シミュレーションのにせ UWB リモコン（sim.fake_uwb.FakeUwb）
    perception = None  # LiDAR の取り付け（None なら点群を受けない）
    cloud = None  # (受けた時刻, 機体座標の障害物の点 M×2, 受けたときの Go2 の位置か None)
    motion = None

    def __init__(self, simulate_uwb=False, perception=None):
        self.pose = None
        self.uwb = None
        self.perception = perception
        self.node = rclpy.create_node("go2_follow_positions")
        self.node.create_subscription(SportModeState, STATE_TOPIC, self.on_pose, qos_profile_sensor_data)
        self.node.create_subscription(UwbState, UWB_STATE_TOPIC, self.on_uwb, qos_profile_sensor_data)
        if perception is not None:
            self.node.create_subscription(PointCloud2, LIDAR_TOPIC, self.on_cloud, qos_profile_sensor_data)
        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        if simulate_uwb:
            from sim.fake_uwb import FakeUwb
            self.fake = FakeUwb()
            self.executor.add_node(self.fake)
        self.thread = threading.Thread(target=self.executor.spin, name="go2-follow-positions", daemon=True)
        self.thread.start()

    def on_pose(self, msg):
        now = time.monotonic()
        pose = (float(msg.position[0]), float(msg.position[1]), float(msg.imu_state.rpy[2]))
        self.pose = (now, pose) if all(map(math.isfinite, pose)) else None
        speed = math.hypot(float(msg.velocity[0]), float(msg.velocity[1]))
        yaw_speed = abs(float(msg.yaw_speed))
        previous = self.motion
        still_since = None
        if speed <= 0.05 and yaw_speed <= 0.05:
            still_since = now
            if previous is not None and now - previous[0] <= STATE_TIMEOUT and previous[1] is not None:
                still_since = previous[1]
        self.motion = (now, still_since)

    def stationary_after(self, start):
        sample = self.motion
        return (sample is not None and sample[1] is not None
                and time.monotonic() - sample[0] <= STATE_TIMEOUT
                and sample[0] - max(sample[1], start) >= STOP_CONFIRM_S)

    def on_uwb(self, msg):
        now = time.monotonic()
        self.uwb = (now, float(msg.distance_est), float(msg.orientation_est),
                    int(msg.channel), int(msg.error_state), self._recent_pose(now))

    def on_cloud(self, msg):
        points = point_cloud2.read_points(msg, field_names=("x", "y", "z"), skip_nans=True)
        xyz = np.column_stack([points[name] for name in ("x", "y", "z")])
        now = time.monotonic()
        self.cloud = (now, obstacle_points(xyz, self.perception), self._recent_pose(now))

    def obstacles(self, max_age=CLOUD_FRESH_S):
        """新しい点群から求めた、機体座標の障害物の点（M×2）。届いていない・古ければ None。"""
        cloud = self.cloud
        if cloud is None or time.monotonic() - cloud[0] > max_age:
            return None
        return cloud[1]

    def obstacle_snapshot(self):
        """地図用：障害物の点（オドメトリ座標・間引き）と、Go2 から見た近さ。点群が無ければ None。"""
        cloud = self.cloud
        if cloud is None or time.monotonic() - cloud[0] > CLOUD_FRESH_S:
            return None
        _, body, pose = cloud
        result = {"points": [], "nearest": None, "nearest_bearing": None,
                  "front_free": free_length(body, 0.0)}
        if math.isinf(result["front_free"]):
            result["front_free"] = None
        if len(body):
            ranges = np.hypot(body[:, 0], body[:, 1])
            i = int(np.argmin(ranges))
            result["nearest"] = float(ranges[i])
            result["nearest_bearing"] = float(math.atan2(body[i, 1], body[i, 0]))
            if pose is not None:
                shown = np.unique(np.round(body / MAP_GRID), axis=0) * MAP_GRID
                shown = shown[::max(1, -(-len(shown) // MAP_MAX_POINTS))]
                x, y, yaw = pose
                c, s = math.cos(yaw), math.sin(yaw)
                world = np.column_stack([x + c * shown[:, 0] - s * shown[:, 1],
                                         y + s * shown[:, 0] + c * shown[:, 1]])
                result["points"] = np.round(world, 2).tolist()
        return result

    def _recent_pose(self, now):
        pose = self.pose
        return pose[1] if pose and now - pose[0] <= STATE_TIMEOUT else None

    def measurement(self, max_age=UWB_FRESH_S):
        """新しい UWB の測定 (距離 [m], 方向 [rad]、左が正)。古い・エラー・不正なら None。"""
        sample = self.uwb
        if sample is None or time.monotonic() - sample[0] > max_age:
            return None
        _, distance, bearing, _, error, _ = sample
        if error != 0 or not (distance > 0 and math.isfinite(distance) and math.isfinite(bearing)):
            return None
        return distance, math.atan2(math.sin(bearing), math.cos(bearing))

    def snapshot(self):
        now = time.monotonic()
        pose = self._recent_pose(now)
        result = {"go2": pose, "uwb": None}
        if self.fake is not None:
            result["sim_tag"] = self.fake.tag.position
        if self.perception is not None:
            result["obstacles"] = self.obstacle_snapshot()
        sample = self.uwb
        if sample is None or now - sample[0] > UWB_STATE_TIMEOUT:
            return result
        _, distance, bearing, channel, error, pose_at_sample = sample
        uwb = {"channel": channel, "error": error, "distance": None, "bearing": None, "position": None}
        if error == 0 and distance > 0 and math.isfinite(distance) and math.isfinite(bearing):
            bearing = math.atan2(math.sin(bearing), math.cos(bearing))
            uwb.update(distance=distance, bearing=bearing)
            if pose is not None and pose_at_sample is not None:
                x, y, yaw = pose_at_sample
                uwb["position"] = (x + distance * math.cos(yaw + bearing),
                                   y + distance * math.sin(yaw + bearing))
        result["uwb"] = uwb
        return result

    def close(self):
        self.executor.shutdown()
        self.thread.join()
        if self.fake is not None:
            self.fake.destroy_node()
        self.node.destroy_node()


@dataclass(frozen=True)
class WalkConfig:
    stop_distance: float = 1.0          # リモコンにこれより近づいたら止まる [m]
    resume_margin: float = 0.3          # 止まった後は stop_distance + これより離れたら歩き出す [m]
    max_speed: float = 0.4              # 前進の速さの上限 [m/s]
    speed_gain: float = 0.8             # 前進の速さ = これ × (距離 − stop_distance)
    max_turn: float = 0.8               # 旋回の速さの上限 [rad/s]
    turn_gain: float = 1.5              # 旋回の速さ = これ × 方向
    turn_only: float = math.radians(35)  # 方向のずれがこれより大きい間は、その場で回るだけ
    face_deadband: float = math.radians(10)
    acc: float = 0.6                    # 前進の加速度の上限 [m/s^2]（減速は制限しない）
    turn_acc: float = 2.0               # 旋回の加速度の上限 [rad/s^2]


@dataclass(frozen=True)
class SideConfig:
    """人（リモコン）の横に並んで歩くときの設定。"""
    side: int = 1                 # 1: 人の左、-1: 人の右、0: 後ろからついていく（以前の動き）
    auto: bool = True             # 左右のうち Go2 に近い側に並ぶ（side が 0 でないとき。False なら side の側だけ）
    switch_margin: float = 0.5    # 反対側がこれだけ近くなるまで、並ぶ側を変えない [m]
    offset: float = 1.0           # 人の横へ離れる距離 [m]
    lead: float = 0.4             # 人より前に出る距離 [m]（横だが少し前を歩き、ペースメーカーになる）
    near: float = 0.8             # 横の位置までこれより近づいたら並んで歩く [m]
    far: float = 1.5              # 並んでいて、横の位置からこれより離れたら回り込み直す [m]
    hold: float = 0.25            # 人が止まっていて、横の位置までこれより近ければ止まる [m]
    min_person: float = 0.6       # 人にこれより近いときは、人へ近づく向きに動かない [m]
    gain: float = 0.8             # 横の位置とのずれを詰める速さ [1/s]
    max_lateral: float = 0.25     # 横歩きの速さの上限 [m/s]
    lateral_free: float = 0.3     # 並んで歩く向きにこれだけ空きがなければ動かない [m]
    heading_step: float = 0.4     # 人がこれだけ動いたら、その向きを人の進む向きとする [m]
    smooth: float = 0.3           # 人の位置・速さのならし（新しい測定の重み）
    still_speed: float = 0.1      # 人がこれより遅ければ止まっているとみなす [m/s]
    person_radius: float = 0.3    # 回り込むとき、人を障害物としてよける半径 [m]


def side_config(env):
    """FOLLOW_SIDE（auto・left・right・behind、空なら auto：近い側）と FOLLOW_LEAD（人より前に出る
    距離 [m]、空なら 0.4）から SideConfig を作る。"""
    value = (env.get("FOLLOW_SIDE") or "").strip().lower() or "auto"
    sides = {"auto": 1, "left": 1, "right": -1, "behind": 0}
    if value not in sides:
        raise ValueError("FOLLOW_SIDE は auto・left・right・behind のどれかにしてください")
    auto = value == "auto"
    lead = (env.get("FOLLOW_LEAD") or "").strip()
    if not lead:
        return SideConfig(side=sides[value], auto=auto)
    try:
        lead_m = float(lead)
    except ValueError:
        lead_m = math.nan
    if not 0.0 <= lead_m <= 1.0:
        raise ValueError("FOLLOW_LEAD は 0 から 1 までの数（m）にしてください")
    return SideConfig(side=sides[value], auto=auto, lead=lead_m)


class PersonTracker:
    """UWB の測定から、人（リモコン）のオドメトリ座標の位置・進む向き・速さを推定する。ROS に依存しない。

    向きは、人が heading_step 以上動いたときの移動の向き。まだ動いていなければ None。
    """

    def __init__(self, cfg=SideConfig()):
        self.cfg = cfg
        self.reset()

    def reset(self):
        self.position = None
        self.heading = None
        self.velocity = (0.0, 0.0)
        self.anchor = None
        self.time = None

    def update(self, now, position):
        a = self.cfg.smooth
        if self.position is None:
            self.position = self.anchor = position
            self.velocity = (0.0, 0.0)
        else:
            px, py = self.position
            x, y = px + a * (position[0] - px), py + a * (position[1] - py)
            dt = now - self.time
            if dt > 0:
                vx, vy = (x - px) / dt, (y - py) / dt
                self.velocity = (self.velocity[0] + a * (vx - self.velocity[0]),
                                 self.velocity[1] + a * (vy - self.velocity[1]))
            self.position = (x, y)
            dx, dy = x - self.anchor[0], y - self.anchor[1]
            if math.hypot(dx, dy) >= self.cfg.heading_step:
                self.heading = math.atan2(dy, dx)
                self.anchor = self.position
        self.time = now

    def speed_along(self, heading):
        """人の速さのうち、向き heading の成分（後ろ向きは 0）[m/s]。"""
        return max(0.0, self.velocity[0] * math.cos(heading) + self.velocity[1] * math.sin(heading))


def _clamp(value, limit):
    return max(-limit, min(limit, value))


def walk_velocity(distance, bearing, front_blocked, walking, cfg=WalkConfig()):
    """UWB の距離・方向から (前進 [m/s], 旋回 [rad/s], 歩いているか) を求める。

    止まる距離に行き違いの幅（resume_margin）を持たせ、止まる・歩くを繰り返さないようにする。
    前に障害物があれば前進しない（その場の旋回だけ）。後ろ・横へは動かない。
    """
    limit = cfg.stop_distance + (0.0 if walking else cfg.resume_margin)
    walking = distance > limit
    if not walking:
        return 0.0, 0.0, False
    turn = 0.0 if abs(bearing) < cfg.face_deadband else _clamp(cfg.turn_gain * bearing, cfg.max_turn)
    forward = 0.0
    if walking and abs(bearing) < cfg.turn_only and not front_blocked:
        forward = min(cfg.max_speed, cfg.speed_gain * (distance - cfg.stop_distance)) * math.cos(bearing)
    return max(0.0, forward), turn, walking


def _ramp_up(current, target, step):
    """target へ近づける。速くなる向きだけ step で制限し、遅くなる・止まる向きはすぐ従う。"""
    if current * target >= 0 and abs(target) > abs(current):
        return current + math.copysign(min(step, abs(target) - abs(current)), target)
    return target


class WalkToUwb:
    """このプログラムが UWB の位置へ Go2 を歩かせる。"""

    def __init__(self, link, positions, cfg=WalkConfig(), avoid=AvoidConfig(), side=SideConfig()):
        self.link = link
        self.positions = positions
        self.side_cfg = side
        self.person = PersonTracker(side)
        self.beside = False   # 人の横に並んで歩いているか（回り込んでいる間は False）
        self.facing_guess = None  # 人がまだ動いていないときに仮に使う人の向き
        self.waiting = False      # 人の横で止まり、人の方を向いているか
        self.beside_side = None   # いま並んでいる側（1: 人の左、-1: 右）。追尾を始めてから決める
        self.moved_from = None  # 回った量を数え始めたときの Go2 の位置
        self.use_pc_lidar = link.obstacle_authority == "pc"
        self.cfg = cfg
        self.avoid = avoid
        self.side = 0   # 障害物をよけている側（choose_heading）
        self.heading = None  # 地図用：いま進もうとしている向き（オドメトリ座標の角度）
        self.goal = None     # 地図用：並ぼうとしている人の横の位置（オドメトリ座標）
        self.lock = threading.Lock()
        self.command_lock = threading.Lock()
        self.halt = threading.Event()
        self.standing_up = False
        self.stop_unconfirmed = False
        self.stop_epoch = 0
        self.owner = None
        self.thread = None
        self.fault = None
        self.message = ""
        self.velocity = (0.0, 0.0, 0.0)
        self.walking = False
        self.turn_budget_used = 0.0
        self.progress_distance = math.inf

    def start(self, owner, stop_epoch=None):
        with self.lock:
            if stop_epoch is not None and self.stop_epoch != stop_epoch:
                raise RuntimeError(STOPPED)
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None:
                raise RuntimeError("追尾を開始済みです")
            if self.standing_up:
                raise RuntimeError("Go2 が立ち上がるまで待ってください")
            check_robot(self.link)
            if self.positions.measurement() is None:
                raise RuntimeError("UWB リモコンの測位が届いていません")
            if self.use_pc_lidar and self._pc_obstacles() is None:
                raise RuntimeError("LiDAR の点群が届いていません")
            if owner.is_set():
                raise RuntimeError("ブラウザとの通信が途切れました")
            self.owner = owner
            self.fault = None
            self.message = "追尾を始めます"
            self.velocity = (0.0, 0.0, 0.0)
            self.walking = False
            self.side = 0
            self.turn_budget_used = 0.0
            self.progress_distance = math.inf
            self.moved_from = None
            self.person.reset()
            self.beside = False
            self.facing_guess = None
            self.waiting = False
            self.beside_side = None
            self.halt.clear()
            self.thread = threading.Thread(target=self._run, name="go2-walk-to-uwb", daemon=True)
            self.thread.start()

    def stand(self):
        with self.lock:
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError("追尾や立ち上がりが終わってから操作してください")
            check_robot_state(self.link)
            posture = self.link.posture()
            if posture == STANDING:
                return "Go2 は立っています"
            steps = ACTIONS["stand"].sequence
            if self.link.error_code() == STAND_LOCK:
                steps = steps[1:]
            elif posture == SITTING:
                steps = ACTIONS["rise_sit"].sequence
            elif posture != LYING:
                raise RuntimeError("リモコンで Go2 を伏せさせてから立たせてください")
            self.halt.clear()
            self.standing_up = True
        try:
            for api, delay in steps:
                check_robot_state(self.link)
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    raise RuntimeError("立ち上がりの指令を中断しました")
            check_robot(self.link)
            return "Go2 が立ちました"
        finally:
            with self.lock:
                self.standing_up = False

    def sit(self):
        """追尾していない、立った Go2 を座らせる（おすわり）。"""
        with self.lock:
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError("追尾や立ち上がりが終わってから操作してください")
            check_robot_state(self.link)
            posture = self.link.posture()
            if posture in (SITTING, LYING):
                return "Go2 は座っています" if posture == SITTING else "Go2 は伏せています"
            if posture != STANDING:
                raise RuntimeError("Go2 の姿勢がわからないため座らせません")
            self.halt.clear()
            self.standing_up = True
        try:
            for api, delay in ACTIONS["sit"].sequence:
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    raise RuntimeError("座る指令を中断しました")
            check_robot_state(self.link)
            if self.link.posture() != SITTING:
                raise RuntimeError("Go2 が座ったことを確認できません")
            return "Go2 が座りました"
        finally:
            with self.lock:
                self.standing_up = False

    def lie_down(self):
        """追尾していない Go2 を伏せさせる（座っていれば、立ってから伏せる）。"""
        with self.lock:
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError("追尾や立ち上がりが終わってから操作してください")
            check_robot_state(self.link)
            posture = self.link.posture()
            if posture == LYING:
                return "Go2 は伏せています"
            if posture == SITTING:
                steps = ACTIONS["rise_sit"].sequence + ACTIONS["lie_down"].sequence
            elif posture == STANDING:
                steps = ACTIONS["lie_down"].sequence
            else:
                raise RuntimeError("Go2 の姿勢がわからないため伏せさせません")
            self.halt.clear()
            self.standing_up = True
        try:
            for api, delay in steps:
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    raise RuntimeError("伏せる指令を中断しました")
            check_robot_state(self.link)
            if self.link.posture() != LYING:
                raise RuntimeError("Go2 が伏せたことを確認できません")
            return "Go2 が伏せました"
        finally:
            with self.lock:
                self.standing_up = False

    def _run(self):
        try:
            while not self.halt.wait(CONTROL_PERIOD):
                self._tick(CONTROL_PERIOD)
        except RuntimeError as exc:
            self.fault = str(exc)
        except Exception:
            log.exception("追尾の制御で異常が起きました")
            self.fault = "追尾の制御で異常が起きました"
        if self.fault is not None and not self.halt.is_set():
            try:
                self._send_stop()
            except RuntimeError as exc:
                self.fault = str(exc)

    def _tick(self, dt):
        check_robot(self.link)
        measured = self.positions.measurement()
        if measured is None:
            self.heading = None
            target = (0.0, 0.0)
            self.walking = False
            self.message = "UWB リモコンを見失いました。止まって待っています"
        else:
            points = self._pc_obstacles() if self.use_pc_lidar else None
            if self.use_pc_lidar and points is None:
                self.heading = None
                self.walking = False
                self.message = "LiDAR の点群が途切れました。止まって待っています"
                target = (0.0, 0.0)
            else:
                distance, bearing = measured
                pose = self.link.pose()
                if self.side_cfg.side and pose is not None:
                    target, progress = self._steer_beside(distance, bearing, pose, points)
                else:
                    target = self._steer(distance, bearing, points)
                    progress = distance
                    target = (target[0], 0.0, target[1])
                self._count_turn(progress, pose, abs(target[2]) * dt)
        if len(target) == 2:
            target = (target[0], 0.0, target[1])
        previous = self.velocity
        self.velocity = (_ramp_up(previous[0], target[0], self.cfg.acc * dt),
                         _ramp_up(previous[1], target[1], self.cfg.acc * dt),
                         _ramp_up(previous[2], target[2], self.cfg.turn_acc * dt))
        if any(self.velocity):
            self._send_motion(Command(MOVE, {"x": round(self.velocity[0], 3), "y": round(self.velocity[1], 3),
                                              "z": round(self.velocity[2], 3)}))
        elif any(previous):
            self._send_stop()

    def _count_turn(self, progress, pose, turned):
        """近づけない・動けないまま回り続けたら止める。progress は目標までの距離（None なら着いている）。"""
        moved = (pose is not None and self.moved_from is not None
                 and math.hypot(pose[0] - self.moved_from[0], pose[1] - self.moved_from[1]) >= MOVED_PROGRESS_M)
        if progress is None or moved or self.progress_distance - progress >= TURN_PROGRESS_M:
            self.progress_distance = math.inf if progress is None else progress
            self.turn_budget_used = 0.0
            self.moved_from = pose
            return
        if self.moved_from is None:
            self.moved_from = pose
        self.progress_distance = min(self.progress_distance, progress)
        self.turn_budget_used += turned
        if self.turn_budget_used >= MAX_TURN_WITHOUT_PROGRESS:
            raise RuntimeError("進む方向が見つからないまま 1.5 周回ったため追尾を中止しました")

    def _pc_obstacles(self):
        if self.link.reading(time.time()).front == SENSOR_LOST:
            return None
        return self.positions.obstacles()

    def _steer(self, distance, bearing, points, cfg=None, goal="リモコン"):
        """目標（既定はリモコン）の距離・方向から前進と旋回の速度を決める。"""
        cfg = cfg or self.cfg
        self.heading = None
        blocked = self.use_pc_lidar and self.link.reading(time.time()).front_blocked
        forward, turn, self.walking = walk_velocity(distance, bearing, blocked, self.walking, cfg)
        if not self.walking:
            self.side = 0
            self.message = f"リモコンのそばで待っています（{distance:.1f} m）"
            return forward, turn

        heading = bearing
        if self.use_pc_lidar:
            travel = distance - cfg.stop_distance
            heading, free, self.side = choose_heading(points, bearing, travel, self.side, self.avoid)
            if heading is None:
                self.message = f"回り込める道が見つかりません。止まっています（{goal}まで {distance:.1f} m）"
                return 0.0, 0.0
            forward, turn, self.walking = walk_velocity(distance, heading, blocked, True, cfg)
            # 空きが少ないほど遅く進む（空きの手前 0.1 m で止まる速さ）。
            forward = min(forward, max(0.0, cfg.speed_gain * (free - 0.1)))

        pose = self.link.pose()
        if pose is not None:
            self.heading = pose[2] + heading
        if not self.use_pc_lidar:
            self.message = f"追尾指令を送っています（{goal}まで {distance:.1f} m、障害物判定は Go2 本体）"
        elif blocked:
            self.message = f"前に障害物があるため、向きを変えています（{goal}まで {distance:.1f} m）"
        elif self.side:
            self.message = (f"障害物を{'左' if self.side > 0 else '右'}によけて、"
                            f"{goal}へ向かっています（{distance:.1f} m）")
        else:
            self.message = f"{goal}へ歩いています（{distance:.1f} m）"
        return forward, turn

    def _steer_beside(self, distance, bearing, pose, points):
        """人（リモコン）の横に並ぶ速度 (前進, 横, 旋回) と、横の位置までの距離（並んでいれば None）。

        人の位置と進む向きをオドメトリ座標で推定し、その横 offset [m] の位置を目標にする。
        遠ければ、その位置へ向きを変えてから歩いて回り込む（障害物と人をよける）。
        近ければ、人の進む向きを向き、人の速さに合わせて前・横へ歩いてずれを詰める。
        人が止まって横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        """
        sc = self.side_cfg
        x, y, yaw = pose
        person = (x + distance * math.cos(yaw + bearing), y + distance * math.sin(yaw + bearing))
        self.person.update(time.monotonic(), person)
        px, py = self.person.position
        # 人がまだ動いていなければ、追尾を始めたときの Go2 から人へ向かう向きを人の向きとみなす
        # （毎回求め直すと、Go2 が動くたびに目標が人のまわりを回ってしまう）。
        if self.facing_guess is None:
            self.facing_guess = math.atan2(py - y, px - x)
        facing = self.person.heading if self.person.heading is not None else self.facing_guess

        def goal(side):
            return (px - side * sc.offset * math.sin(facing) + sc.lead * math.cos(facing),
                    py + side * sc.offset * math.cos(facing) + sc.lead * math.sin(facing))

        # 並ぶ側：近いほう。決めた側は、反対側が switch_margin 以上近くなるまで変えない
        # （人のまわりを回り込まない・左右に迷わない）。横に並んでいる間は変えない。
        if not sc.auto:
            self.beside_side = sc.side
        else:
            gaps = {side: math.hypot(goal(side)[0] - x, goal(side)[1] - y) for side in (1, -1)}
            if self.beside_side is None:
                self.beside_side = min(gaps, key=gaps.get)
            elif not self.beside and gaps[-self.beside_side] < gaps[self.beside_side] - sc.switch_margin:
                self.beside_side = -self.beside_side
        gx, gy = goal(self.beside_side)
        ex, ey = gx - x, gy - y
        gap = math.hypot(ex, ey)
        c, s = math.cos(yaw), math.sin(yaw)
        self.goal = (gx, gy)
        where = "左" if self.beside_side > 0 else "右"

        if self.beside and gap > sc.far:
            self.beside = self.waiting = False
        elif not self.beside and gap < sc.near:
            self.beside = True
        if not self.beside:
            gap_bearing = math.atan2(-s * ex + c * ey, c * ex + s * ey)
            body_points = self._with_person(points, distance, bearing)
            # 横の位置の手前（near の半分）で並ぶ動きに切り替わるので、そこまでは止まらずに歩く。
            approach = replace(self.cfg, stop_distance=sc.near / 2, resume_margin=0.0)
            self.walking = True
            forward, turn = self._steer(gap, gap_bearing, body_points, approach, goal=f"人の{where}横")
            return self._keep_off_person((forward, 0.0, turn), distance, bearing), gap

        self.side = 0
        speed = self.person.speed_along(facing)
        wx = speed * math.cos(facing) + sc.gain * ex
        wy = speed * math.sin(facing) + sc.gain * ey
        forward = max(0.0, min(self.cfg.max_speed, c * wx + s * wy))
        lateral = _clamp(-s * wx + c * wy, sc.max_lateral)
        turn_error = math.atan2(math.sin(facing - yaw), math.cos(facing - yaw))
        turn = 0.0 if abs(turn_error) < self.cfg.face_deadband else _clamp(
            self.cfg.turn_gain * turn_error, self.cfg.max_turn)
        self.heading = facing
        self.walking = True
        # 人が止まり、横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        # 人が歩き出すか、横の位置から離れたら、また人と同じ向きで並んで歩く。
        if self.waiting:
            self.waiting = speed < 2 * sc.still_speed and gap < 2 * sc.hold
        else:
            self.waiting = speed < sc.still_speed and gap < sc.hold
        if self.waiting:
            self.heading = yaw + bearing
            turn = 0.0 if abs(bearing) < self.cfg.face_deadband else _clamp(
                self.cfg.turn_gain * bearing, self.cfg.max_turn)
            self.walking = turn != 0.0
            self.message = (f"人の{where}横で止まり、人の方を向いています。カメラの映像で確認してください"
                            if turn else
                            f"人の{where}横で、人の方を向いて待っています（リモコンまで {distance:.1f} m）")
            return (0.0, 0.0, turn), None
        if self.use_pc_lidar:
            if self.link.reading(time.time()).front_blocked:
                forward = 0.0
            if (forward or lateral) and free_length(points, math.atan2(lateral, forward)) < sc.lateral_free:
                self.message = f"並んで歩く向きに障害物があるため止まっています（リモコンまで {distance:.1f} m）"
                return (0.0, 0.0, turn), None
        self.message = f"人の{where}横を歩いています（リモコンまで {distance:.1f} m）"
        return self._keep_off_person((forward, lateral, turn), distance, bearing), None

    def _with_person(self, points, distance, bearing):
        """機体座標の障害物の点に、人のまわりの輪を足す（回り込むとき人にぶつからないように）。"""
        if points is None:
            return None
        r = self.side_cfg.person_radius
        angles = np.linspace(0, 2 * math.pi, 16, endpoint=False)
        ring = np.column_stack([distance * math.cos(bearing) + r * np.cos(angles),
                                distance * math.sin(bearing) + r * np.sin(angles)])
        return np.vstack([points, ring]) if len(points) else ring

    def _keep_off_person(self, velocity, distance, bearing):
        """人に min_person より近いときは、人へ近づく向きの動きを除く。"""
        forward, lateral, turn = velocity
        if distance >= self.side_cfg.min_person:
            return velocity
        ux, uy = math.cos(bearing), math.sin(bearing)
        toward = forward * ux + lateral * uy
        if toward > 0:
            forward, lateral = forward - toward * ux, lateral - toward * uy
            forward = max(0.0, forward)
            lateral = _clamp(lateral, self.side_cfg.max_lateral)
        return forward, lateral, turn

    def _send_motion(self, command):
        with self.command_lock:
            if self.halt.is_set():
                return False
            self.link.send(command)
            return True

    def _send_stop(self):
        with self.command_lock:
            failure = None
            for attempt in range(3):
                if attempt:
                    time.sleep(0.05)
                try:
                    self.link.send(STOP)
                    failure = None
                except Exception as exc:
                    failure = exc
                    log.exception("停止指令の送信に失敗しました")
            if failure is not None:
                raise RuntimeError(STOP_FAILED) from failure

    def plan(self):
        """地図用：追尾中に進もうとしている向き（オドメトリ座標の角度）。無ければ None。"""
        return self.heading if self.owner is not None else None

    def goal_position(self):
        """地図用：追尾中に並ぼうとしている人の横の位置。無ければ None。"""
        return self.goal if self.owner is not None else None

    def status(self, owner):
        with self.lock:
            if self.owner is not owner:
                return None
            if self.fault is not None:
                raise RuntimeError(self.fault)
            return self.message

    def stop(self, owner=None, *, confirm=False):
        with self.lock:
            if owner is not None and self.owner is not owner:
                return False
            if owner is None:
                self.stop_epoch += 1
            self.halt.set()
            stopped_at = time.monotonic()
            if confirm:
                self.stop_unconfirmed = True
            try:
                self._send_stop()
            except RuntimeError:
                self.stop_unconfirmed = True
                raise
            finally:
                if self.thread is not None:
                    self.thread.join()
                    self.thread = None
                self.owner = None
                self.heading = None
                self.goal = None
                self.velocity = (0.0, 0.0, 0.0)
            if confirm:
                deadline = stopped_at + 2.0
                while not self.positions.stationary_after(stopped_at):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(STOP_UNCONFIRMED)
                    time.sleep(0.05)
                self.stop_unconfirmed = False
            return True

    def close(self):
        self.stop()


class SpinningLink:
    """RosLink の受信を裏で処理し続ける RosLink の代わり。

    RosLink は spin_once を呼ばれたときだけ受信を処理する。追尾ページは音声アプリと違って
    制御ループを持たないので、放っておくと自分の指令の受信が古くなり、ほかの送り手と取り違える。
    spin_once は 1 つのロックで順に呼ぶ。裏で見つけた異常は、次の spin_once で 1 回だけ伝える。
    """

    def __init__(self, link, period=0.05):
        self._link = link
        self._lock = threading.Lock()
        self._error = None
        self._halt = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(period,), name="go2-follow-spin", daemon=True)
        self._thread.start()

    def __getattr__(self, name):
        return getattr(self._link, name)

    def _run(self, period):
        while not self._halt.wait(period):
            try:
                with self._lock:
                    self._link.spin_once()
            except RuntimeError as exc:
                self._error = exc
            except Exception:
                log.exception("ROS の受信処理で異常が起きました")

    def spin_once(self):
        with self._lock:
            error, self._error = self._error, None
            if error is not None:
                raise error
            self._link.spin_once()

    def close(self):
        self._halt.set()
        self._thread.join(timeout=2)


class SimTools:
    """シミュレーションの UWB リモコンを動かす。"""

    def __init__(self, tag):
        self.tag = tag

    def place(self, x, y):
        return self.tag.place(x, y)


def create_follow_app(track, page_port, positions, sim=None, camera=None, transcribe=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalOnly, page_port=page_port)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def revalidate_static(request, call_next):
        # 画面を直したあと、ブラウザに残った古い JS・CSS と新しい HTML が混ざらないよう、毎回確かめさせる。
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    def index():
        return FileResponse(STATIC / "follow.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/config")
    def config():
        return {"control": "own", "sim": sim is not None, "camera": camera is not None,
                "voice": transcribe is not None}

    @app.get("/api/camera")
    def camera_image():
        frame = camera.latest() if camera is not None else None
        if frame is None:
            return HttpResponse(status_code=204, headers={"Cache-Control": "no-store"})
        _, kind, data = frame
        return HttpResponse(content=data, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.post("/api/voice")
    async def voice(request: Request):
        """押して話した音声を書き起こし、止める（座る）か、立って追尾を始めるかを決める。

        止める指示は、ここで追尾を止めて座らせる。始める指示は、ここで立たせるだけで、
        追尾はページが /ws/follow で始める（ブラウザが見ている間だけ動くように）。
        """
        if transcribe is None:
            return JSONResponse({"message": "音声認識が使えません"}, status_code=503)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_AUDIO_BYTES:
                raise HTTPException(413, f"音声が大きすぎます（{MAX_AUDIO_BYTES // 2**20} MB まで）")
        text = await run_in_threadpool(transcribe, bytes(body))
        intent = voice_intent(text)
        result = {"text": text, "intent": intent}
        try:
            if intent == VOICE_STOP:
                await run_in_threadpool(track.stop, confirm=True)
                result["message"] = await run_in_threadpool(track.sit)
            elif intent == VOICE_COME and track.owner is not None:
                result["message"] = "もう追尾しています"
            elif intent == VOICE_COME:
                result["message"] = await run_in_threadpool(track.stand)
            else:
                result["message"] = (f"「{text}」は追尾の指示ではありません" if text
                                     else "声が聞き取れませんでした")
        except RuntimeError as exc:
            result["message"] = str(exc)
            return JSONResponse(result, status_code=409)
        return result

    @app.post("/api/stand")
    def stand():
        try:
            return {"message": track.stand()}
        except RuntimeError as exc:
            return JSONResponse({"message": str(exc)}, status_code=409)

    if sim is not None:
        app.add_api_route("/api/sim/stand", stand, methods=["POST"])

        @app.post("/api/sim/uwb")
        def place_uwb(body: dict):
            try:
                return {"position": sim.place(body.get("x"), body.get("y"))}
            except (ValueError, TypeError) as exc:
                return JSONResponse({"message": str(exc)}, status_code=400)

    @app.get("/api/position")
    def position():
        data = positions.snapshot()
        plan = getattr(track, "plan", None)
        if callable(plan):
            data["heading"] = plan()
        goal = getattr(track, "goal_position", None)
        if callable(goal):
            data["goal"] = goal()
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.post("/api/stop")
    def stop():
        try:
            track.stop(confirm=True)
        except RuntimeError as exc:
            return JSONResponse({"message": str(exc)}, status_code=503)
        return {"message": "Go2 の停止を確認しました"}

    @app.post("/api/rest")
    def rest():
        """画面の「止まる」：追尾を止め、止まったことを確かめてから伏せる。"""
        try:
            track.stop(confirm=True)
        except RuntimeError as exc:
            return JSONResponse({"message": str(exc)}, status_code=503)
        try:
            return {"message": track.lie_down()}
        except RuntimeError as exc:
            return JSONResponse({"message": f"止まりました。{exc}"}, status_code=409)

    @app.websocket("/ws/follow")
    async def follow(socket: WebSocket):
        stop_epoch = track.stop_epoch
        await socket.accept()
        owner = threading.Event()
        heartbeat = None
        message = STOPPED

        async def receive_heartbeat():
            try:
                if await socket.receive_text() == "continue":
                    return True
            except WebSocketDisconnect:
                pass
            owner.set()
            return False

        try:
            if await asyncio.wait_for(socket.receive_text(), HEARTBEAT_TIMEOUT) != "start":
                return
            heartbeat = asyncio.create_task(receive_heartbeat())
            await run_in_threadpool(track.start, owner, stop_epoch)
            while (status := await run_in_threadpool(track.status, owner)) is not None:
                await socket.send_json({"message": status, "active": True})
                if not await asyncio.wait_for(heartbeat, HEARTBEAT_TIMEOUT):
                    break
                heartbeat = asyncio.create_task(receive_heartbeat())
        except asyncio.TimeoutError:
            message = "ブラウザとの通信が途切れました"
        except RuntimeError as exc:
            message = str(exc)
        except (WebSocketDisconnect, OSError):
            return
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            try:
                await run_in_threadpool(track.stop, owner)
            except RuntimeError as exc:
                message = str(exc)
                log.error("%s", message)
        try:
            await socket.send_json({"message": message})
            await socket.close()
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass

    return app


def _preload(transcriber):
    try:
        log.info("音声認識のモデルを読み込みました（%.1f 秒）", transcriber.load())
    except Exception:
        log.exception("音声認識のモデルを読み込めません")


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        host, port = listen_address(os.environ)
        page_port = ui_port(os.environ)
        wait_s = wait_ready_seconds(os.environ)
        simulating = sim_mode(os.environ)
        perception = perception_config()
        side = side_config(os.environ)
        from voice_ltl.stt import Transcriber
        transcriber = Transcriber((os.environ.get("WHISPER_MODEL") or "").strip() or "small")
        # 最初の「止まって」が遅れないよう、裏でモデルを読み込んでおく。
        threading.Thread(target=_preload, args=(transcriber,), name="go2-follow-stt", daemon=True).start()
        link = RosLink(perception, obstacle_authority="pc" if simulating else "go2")
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    stop_times = 0
    try:
        link.wait_ready(wait_s)
        link.prepare_onboard_avoidance()
        stop_times = 3
        with (closing(FollowPositions(simulate_uwb=simulating, perception=perception)) as positions,
              closing(SpinningLink(link)) as spinning):
            with (closing(WalkToUwb(spinning, positions, side=side)) as track,
                  closing(SimCamera(positions.node) if simulating else VideoHubCamera()) as camera):
                sim = SimTools(positions.fake.tag) if simulating else None
                log.info("UWB 追尾のページ: http://localhost:%d", page_port)
                uvicorn.run(create_follow_app(track, page_port, positions, sim, camera, transcriber),
                            host=host, port=port, timeout_graceful_shutdown=2)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        pass
    finally:
        link.close(stop_times=stop_times)


if __name__ == "__main__":
    main()
