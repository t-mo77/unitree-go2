"""UWB リモコン追尾の専用ページ。通常の動作指示は扱わない。

UWB の測距と方位を購読し、進む方向と速度を計算して Go2 に送る。
シミュレーション（SIM=1）では、にせ UWB リモコン（sim.fake_uwb）を同じプロセスで動かし、
ページの地図をクリック・ドラッグしてリモコンを動かせる。
"""

import asyncio
import json
import logging
import math
import os
import sys
import threading
import time
import unicodedata
from collections import deque
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import numpy as np
import rclpy
import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response as HttpResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from rclpy.executors import SingleThreadedExecutor
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import PointCloud2
from sensor_msgs_py import point_cloud2
from starlette.concurrency import run_in_threadpool
from unitree_go.msg import SportModeState, UwbState

from go2_nl_control.actions import (ACTIONS, CLASSIC, CLASSIC_WAIT_S, CLASSIC_WALK, LYING, MOVE, SITTING,
                                    STANDING, TO_CLASSIC, state_from_error_code)
from go2_nl_control.executor import STOP, Command, Executor
from go2_nl_control.supervisor import CLEAR, SENSOR_LOST, Step
from sim.human import WALK_SPEED
from voice_ltl.camera import SimCamera, VideoHubCamera
from voice_ltl.avoid import AvoidConfig, choose_heading, follow_cloud_points, free_length
from voice_ltl.person_vision import FollowVision, YoloPersonDetector, angle_difference
from voice_ltl.follow_fall import (add_fall_routes, check_fall_settings, fall_enabled, fall_loop, make_fall_check,
                                  reply_message)
from voice_ltl.follow_settings_store import FollowSettingsStore, follow_settings_path
from voice_ltl.still_images import StillCamera, load_still_images, placeholder_images
from voice_ltl.perception_config import perception_config
from voice_ltl.ros_link import LIDAR_TOPIC, STATE_TIMEOUT, STATE_TOPIC, RosLink
from voice_ltl.voice_command import MAX_VOICE_BYTES, VoiceListener
from voice_ltl.watch import add_watch_routes, make_watch, watch_config, watch_loop
from voice_ltl.web import STATIC, LocalOnly, listen_address, sim_mode, ui_port, wait_ready_seconds

UWB_STATE_TOPIC = "/uwbstate"
UWB_STATE_TIMEOUT = 1.0
HEARTBEAT_TIMEOUT = 3.0
STOPPED = "この画面からの追尾は停止しています"
FALL_PAUSED = "倒れている可能性を検知し、追尾を停止しました。再開するには「追尾開始」を押してください"
STOP_FAILED = "Go2 に停止指令を送れません。純正リモコンで非常停止してください"
STOP_UNCONFIRMED = "Go2 の停止を確認できません。純正リモコンで非常停止してください"
STOP_CONFIRM_S = 0.3
MAX_TURN_WITHOUT_PROGRESS = math.radians(540)  # 進めないまま回ってよい角度（1.5 周）
TURN_PROGRESS_M = 0.15   # 目標までの距離がこれだけ縮んだら、回った量を数え直す [m]
MOVED_PROGRESS_M = 0.3   # Go2 がこれだけ動いても、回った量を数え直す [m]
UWB_FRESH_S = 0.5      # 通常の追尾と追尾開始に使える測位の鮮度 [s]
UWB_GAP_MAX_AGE = 1.0  # 最後の正常な測位から、低速で追尾を続ける上限 [s]
UWB_GAP_MAX_SPEED = 0.20  # [m/s]
UWB_GAP_MAX_TURN = 0.35   # [rad/s]
CLOUD_FRESH_S = 0.5   # これより古い点群は表示・移動の判定に使わない [s]
CLOUD_MAX_POINTS = 3000  # LiDAR 表示に送る点の数の上限
FOLLOW_AVOID = AvoidConfig(half_width=0.40)  # 横へ動くときも胴の前後を含める帯の半幅 [m]
OBSTACLE_MEMORY_S = 1.0  # 再観測されなくなったマスを保持する時間 [s]
OBSTACLE_MEMORY_RANGE = 4.0  # 蓄積する範囲 [m]。最新の点は範囲外でも判定に使う
FOLLOW_BRAKE_DECEL = 0.6  # 点群の空き距離から停止余裕を見積もるための減速度 [m/s²]
CONTROL_PERIOD = 0.1  # 自前の制御が Move を送る間隔 [s]（Move は 1 秒で切れる）
CLASSIC_CHECK_S = 0.5   # 追尾の間、Go2 が ClassicWalk（error_code 2010）かを見る間隔 [s]
CLASSIC_RESEND_S = 5.0  # ClassicWalk の送り直しは、この秒数に 1 回まで
CLASSIC_NOT_ENTERED = "ClassicWalk に入りませんでした（Go2 のソフトが V1.1.6 より前かもしれません）"
# Standing Lock の error_code：StandUp は終わり、BalanceStand はまだ（姿勢は UNKNOWN）。
# api_id の BALANCE_STAND（これも 1002）とは別のもの
STAND_LOCK = 1002
BUSY_WITH_OTHER = "追尾や立ち上がりが終わってから操作してください"
WALK_STATE_LABELS = {
    100: "Agile", 1001: "脱力", STAND_LOCK: "立位ロック", 1004: "伏せ", 1007: "おすわり",
    1013: "バランス立ち", 1015: "通常歩行", 1016: "通常走行", 1017: "持久歩行",
    2006: "伏せ", CLASSIC: "ClassicWalk",
}
log = logging.getLogger(__name__)


# 音声の指示。書き起こしを NFKC にし、空白と句読点を除いてから、言葉が含まれるかで決める。
# 止める言葉を先に調べる（「止まって、こっち来て」のように両方あれば止める）。
VOICE_STOP = "stop"    # 追尾を止めて座る
VOICE_COME = "come"    # 立って追尾を始める
VOICE_MAX_CHARS = 20   # これより長い文は指示とみなさない（会話を拾って動かないように。「ちょっと休憩しようか」程度は通す）
VOICE_OFF = "音声認識が使えません"
VOICE_TOO_LONG = f"音声が長すぎます（{MAX_VOICE_BYTES // 1024} KiB まで）"
VOICE_OFF_VALUES = ("0", "false", "off", "no")   # FOLLOW_VOICE がこのどれかなら声の操作を切る
VOICE_ON_VALUES = ("", "1", "true", "on", "yes")
WHISPER_MODEL = "small"   # WHISPER_MODEL の既定
WHISPER_THREADS = 2       # WHISPER_THREADS の既定（追尾の制御と同じ PC で動かすので控えめ）
STOP_PHRASES = ("止まって", "止まれ", "とまって", "とまれ", "止まろう", "とまろう", "停止", "ストップ", "stop",
                "待て", "待って", "まて", "まって", "やめて", "おすわり", "お座り", "座って", "すわって",
                "休憩", "きゅうけい", "休もう", "やすもう", "一休み", "ひとやすみ", "おしまい", "終わり", "おわり")
COME_PHRASES = ("動いて", "うごいて", "こっち来て", "こっちきて", "こっちに来て", "こっちにきて",
                "来て", "おいで", "ついてきて", "ついて来て", "付いてきて", "付いて来て",
                "追いかけて", "追尾開始", "スタート", "行こう", "いこう", "行くよ", "いくよ",
                "歩こう", "あるこう", "歩くよ", "あるくよ", "出発", "しゅっぱつ")
# 止める言葉を含むが、止める言葉ではないふだんの言葉（「まとまって」は「とまって」「まって」を含む）。
# 外してから STOP_PHRASES を見る。
NOT_STOP = ("まとめて", "まとまって")


def voice_intent(text):
    """書き起こした文から VOICE_STOP・VOICE_COME・None（追尾の指示ではない）を決める。"""
    t = "".join(ch for ch in unicodedata.normalize("NFKC", text).lower()
                if not (ch.isspace() or unicodedata.category(ch)[0] in "PSZ"))
    if not t or len(t) > VOICE_MAX_CHARS:
        return None
    rest = t
    for word in NOT_STOP:
        rest = rest.replace(word, "")
    if any(word in rest for word in STOP_PHRASES):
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


class FollowLidarSettings(BaseModel):
    model_config = ConfigDict(frozen=True, allow_inf_nan=False, extra="forbid")

    enabled: bool = False
    x_cm: float = Field(0, ge=-50, le=50)
    y_cm: float = Field(0, ge=-50, le=50)
    z_cm: float = Field(0, ge=-50, le=50)
    pitch_deg: float = Field(0, ge=-180, le=180)
    yaw_deg: float = Field(0, ge=-180, le=180)
    min_height_cm: float = Field(ge=-80, le=150)
    max_height_cm: float = Field(ge=-80, le=150)
    ignore_radius_cm: float = Field(0, ge=0, le=100)


def _body_to_map_rotation(yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, s], [-s, c]])


@dataclass(frozen=True)
class FollowCloud:
    received_at: float
    body: np.ndarray
    view: np.ndarray
    settings: FollowLidarSettings
    pose: tuple | None = None
    cells: np.ndarray | None = None  # 地図座標の x, y と最終観測時刻

    def obstacles(self, now, pose):
        if self.cells is None or pose is None:
            return self.body
        recent = self.cells[now - self.cells[:, 2] <= OBSTACLE_MEMORY_S, :2]
        return (recent - pose[:2]) @ _body_to_map_rotation(pose[2]).T


class FollowPositions:
    """追尾開始前から UWB・姿勢・LiDAR を購読する。"""

    fake = None   # シミュレーションのにせ UWB リモコン（sim.fake_uwb.FakeUwb）
    perception = None  # LiDAR の取り付け（None なら点群を受けない）
    lidar_settings = None
    cloud = None
    motion = None
    uwb = None
    last_valid_uwb = None
    walk_state = None

    def __init__(self, simulate_uwb=False, perception=None, lidar_defaults=None, *, gazebo_human=False):
        self.pose = None
        self.perception = perception
        if perception is not None:
            self.lidar_defaults = lidar_defaults or default_lidar_settings(perception, enabled=gazebo_human)
            self.lidar_settings = self.lidar_defaults
        self.node = rclpy.create_node("go2_follow_positions")
        self.node.create_subscription(SportModeState, STATE_TOPIC, self.on_pose, qos_profile_sensor_data)
        self.node.create_subscription(UwbState, UWB_STATE_TOPIC, self.on_uwb, qos_profile_sensor_data)
        if perception is not None:
            self.node.create_subscription(PointCloud2, LIDAR_TOPIC, self.on_cloud, qos_profile_sensor_data)
        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        if simulate_uwb:
            from sim.fake_uwb import FakeUwb
            self.fake = FakeUwb(gazebo_human=gazebo_human)
            self.executor.add_node(self.fake)
        self.thread = threading.Thread(target=self.executor.spin, name="go2-follow-positions", daemon=True)
        self.thread.start()

    def on_pose(self, msg):
        now = time.monotonic()
        pose = (float(msg.position[0]), float(msg.position[1]), float(msg.imu_state.rpy[2]))
        self.pose = (now, pose) if all(map(math.isfinite, pose)) else None
        self.walk_state = (now, int(msg.error_code))
        speed = math.hypot(float(msg.velocity[0]), float(msg.velocity[1]))
        yaw_speed = abs(float(msg.yaw_speed))
        previous = self.motion
        still_since = None
        if speed <= 0.05 and yaw_speed <= 0.05:
            still_since = now
            if previous is not None and now - previous[0] <= STATE_TIMEOUT and previous[1] is not None:
                still_since = previous[1]
        self.motion = (now, still_since, speed)

    def stationary_after(self, start=-math.inf):
        sample = self.motion
        return (sample is not None and sample[1] is not None
                and time.monotonic() - sample[0] <= STATE_TIMEOUT
                and sample[0] - max(sample[1], start) >= STOP_CONFIRM_S)

    def on_uwb(self, msg):
        now = time.monotonic()
        sample = (now, float(msg.distance_est), float(msg.orientation_est),
                  int(msg.channel), int(msg.error_state), self._recent_pose(now))
        previous = self.uwb
        self.uwb = sample
        if self._valid_uwb(sample):
            self.last_valid_uwb = sample
        elif previous is not None and previous[3] != sample[3]:
            self.last_valid_uwb = None

    def on_cloud(self, msg):
        now = time.monotonic()
        points = point_cloud2.read_points(msg, field_names=("x", "y", "z"), skip_nans=True)
        xyz = np.column_stack([points[name] for name in ("x", "y", "z")])
        settings = self.lidar_settings
        cfg = self.perception
        # y の補正は取り付けの回転後、機体の左方向に加える。
        perception = replace(cfg, lidar_x=cfg.lidar_x + settings.x_cm / 100,
                             lidar_y=cfg.lidar_y + settings.y_cm / 100, lidar_z=cfg.lidar_z + settings.z_cm / 100,
                             lidar_pitch=cfg.lidar_pitch + math.radians(settings.pitch_deg),
                             lidar_yaw=cfg.lidar_yaw + math.radians(settings.yaw_deg),
                             z_min=settings.min_height_cm / 100, z_max=settings.max_height_cm / 100)
        avoid = replace(FOLLOW_AVOID, self_radius=settings.ignore_radius_cm / 100)
        obstacles, view = follow_cloud_points(xyz, perception, avoid)
        pose = self._recent_pose(now)
        cells = None if pose is None else self._update_obstacle_cells(now, pose, obstacles, settings)
        self.cloud = FollowCloud(now, obstacles, view, settings, pose, cells)

    def _update_obstacle_cells(self, now, pose, obstacles, settings):
        previous = self._fresh_cloud(now, CLOUD_FRESH_S)
        grid = FOLLOW_AVOID.grid
        position = np.asarray(pose[:2])
        world = obstacles @ _body_to_map_rotation(pose[2]) + position
        current = np.column_stack([np.rint(world / grid) * grid, np.full(len(world), now)])
        if (previous is not None and previous.settings is settings and previous.cells is not None
                and math.dist(previous.pose[:2], pose[:2]) <= 0.5):
            old = previous.cells
            keep = ((now - old[:, 2] <= OBSTACLE_MEMORY_S)
                    & (np.linalg.norm(old[:, :2] - position, axis=1) <= OBSTACLE_MEMORY_RANGE))
            current = np.concatenate([current, old[keep]])
        # 新しい観測を先に並べ、マスごとに最初の観測を残す。
        _, indices = np.unique(current[:, :2], axis=0, return_index=True)
        return current[indices]

    def _fresh_cloud(self, now, max_age):
        cloud = self.cloud
        if cloud is None or cloud.settings is not self.lidar_settings or now - cloud.received_at > max_age:
            return None
        return cloud

    def obstacles(self, max_age=CLOUD_FRESH_S):
        """最近観測した障害物マスの中心（機体座標）。点群が古ければ None。"""
        now = time.monotonic()
        cloud = self._fresh_cloud(now, max_age)
        return None if cloud is None else cloud.obstacles(now, self._recent_pose(now))

    def obstacle_snapshot(self, now=None, pose=None):
        """LiDAR 表示用の機体座標の点（高さ付き）と距離。点群が無いか古ければ None。

        nearest・front_free は回避判定と同じ cells から求める。points は 3D 表示用で、
        障害物の判定より上の点も含む。band は障害物とみなす高さの範囲 [z_min, z_max]。
        """
        if now is None:
            now = time.monotonic()
            pose = self._recent_pose(now)
        cloud = self._fresh_cloud(now, CLOUD_FRESH_S)
        if cloud is None:
            return None
        body = cloud.obstacles(now, pose)
        view, settings = cloud.view, cloud.settings
        front_free = free_length(body, 0.0, FOLLOW_AVOID)
        step = max(1, -(-len(view) // CLOUD_MAX_POINTS))
        view = view[::step]
        if cloud.pose is not None and pose is not None:
            world_xy = view[:, :2] @ _body_to_map_rotation(cloud.pose[2]) + cloud.pose[:2]
            view = np.column_stack([(world_xy - pose[:2]) @ _body_to_map_rotation(pose[2]).T, view[:, 2]])
        result = {"points": np.round(view, 2).tolist(),
                  "cells": np.round(body, 3).tolist(), "cell_size": FOLLOW_AVOID.grid,
                  "band": [settings.min_height_cm / 100, settings.max_height_cm / 100],
                  "nearest": None, "nearest_bearing": None,
                  "front_free": None if math.isinf(front_free) else front_free}
        if len(body):
            ranges = np.hypot(body[:, 0], body[:, 1])
            i = int(np.argmin(ranges))
            result["nearest"] = float(ranges[i])
            result["nearest_bearing"] = float(math.atan2(body[i, 1], body[i, 0]))
        return result

    def _recent_pose(self, now):
        pose = self.pose
        return pose[1] if pose and now - pose[0] <= STATE_TIMEOUT else None

    @staticmethod
    def _valid_uwb(sample):
        _, distance, bearing, _, error, _ = sample
        return error == 0 and distance > 0 and math.isfinite(distance) and math.isfinite(bearing)

    @staticmethod
    def _uwb_position(sample):
        _, distance, bearing, _, _, pose = sample
        x, y, yaw = pose
        return x + distance * math.cos(yaw + bearing), y + distance * math.sin(yaw + bearing)

    def measurement(self, max_age=UWB_FRESH_S):
        """新しい UWB の測定 (距離 [m], 方向 [rad]、左が正)。古い・エラー・不正なら None。"""
        sample = self.uwb
        if sample is None or time.monotonic() - sample[0] > max_age or not self._valid_uwb(sample):
            return None
        _, distance, bearing, _, _, _ = sample
        return distance, math.atan2(math.sin(bearing), math.cos(bearing))

    def measurement_during_gap(self, pose):
        """最後に測れた位置を、現在の機体から見た距離と方向に換算する。"""
        sample = self.last_valid_uwb
        latest = self.uwb
        if (pose is None or sample is None or sample[5] is None or latest is None or sample[3] != latest[3]
                or time.monotonic() - sample[0] > UWB_GAP_MAX_AGE):
            return None
        x, y = self._uwb_position(sample)
        dx, dy = x - pose[0], y - pose[1]
        bearing = math.atan2(dy, dx) - pose[2]
        return math.hypot(dx, dy), math.atan2(math.sin(bearing), math.cos(bearing))

    def snapshot(self):
        now = time.monotonic()
        pose = self._recent_pose(now)
        result = {"go2": pose, "uwb": None}
        walk_state = self.walk_state
        if walk_state is not None and now - walk_state[0] <= STATE_TIMEOUT:
            code = walk_state[1]
            result["walk_state"] = {"code": code, "label": WALK_STATE_LABELS.get(code),
                                    "standing": state_from_error_code(code) == STANDING}
        motion = self.motion
        if motion is not None and now - motion[0] <= STATE_TIMEOUT and math.isfinite(motion[2]):
            result["go2_speed"] = motion[2]
        if self.fake is not None:
            result["sim_tag"] = self.fake.tag_position()
            person_speed = self.fake.human_speed()
            if person_speed is not None:
                result["sim_tag_speed"] = person_speed
        if self.perception is not None:
            result["obstacles"] = self.obstacle_snapshot(now, pose)
            if self.lidar_settings is not None:
                result["lidar_enabled"] = self.lidar_settings.enabled
        sample = self.uwb
        if sample is None or now - sample[0] > UWB_STATE_TIMEOUT:
            return result
        _, distance, bearing, channel, error, pose_at_sample = sample
        uwb = {"channel": channel, "error": error, "distance": None, "bearing": None, "position": None}
        if self._valid_uwb(sample):
            bearing = math.atan2(math.sin(bearing), math.cos(bearing))
            uwb.update(distance=distance, bearing=bearing)
            if pose is not None and pose_at_sample is not None:
                uwb["position"] = self._uwb_position(sample)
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
    side: int = 1                 # 1: 人の左、-1: 人の右、0: 後ろからついていく
    auto: bool = True             # 左右のうち Go2 に近い側に並ぶ（side が 0 でないとき。False なら side の側だけ）
    switch_margin: float = 0.5    # 反対側がこれだけ近くなるまで、並ぶ側を変えない [m]
    offset: float = 1.0           # 人の横へ離れる距離 [m]
    lead: float = 0.4             # 人より前に出る距離 [m]（横だが少し前を歩き、ペースメーカーになる）
    near: float = 0.8             # 横の位置までこれより近づいたら並んで歩く [m]
    far: float = 1.5              # 並んでいて、横の位置からこれより離れたら回り込み直す [m]
    hold: float = 0.25            # 人が止まっていて、横の位置までこれより近ければ止まる [m]
    min_person: float = 0.7       # 人にこれより近いときは、人へ近づく向きに動かない [m]（足元に寄らない）
    gain: float = 0.8             # 横の位置とのずれを詰める速さ [1/s]
    max_lateral: float = 0.2      # 横歩きの速さの上限 [m/s]
    diagonal_limit: float = math.pi / 2  # 前進しながら横に動く角度の上限（90°で制限なし）
    # 人の位置・向きの推定。UWB の位置は人が止まっていても揺れるので、揺れに目標が振り回されないようにする。
    # 高齢者は歩くのが遅い（0.3 m/s を下回る人もいる）。遅い歩きも拾えるよう、長めの時間で動きを見る。
    median_s: float = 1.5         # 人の位置は、この間の測定の中央値 [s]
    velocity_s: float = 2.0       # 人の速さは、この間に中央値の位置が動いた量から求める [s]
    walk_speed: float = 0.15      # これより速く動いていれば歩いているとみなす [m/s]
    walk_confirm_s: float = 1.0   # 歩いている状態がこれだけ続いたら、その向きを人の向きにする [s]
    # 歩き出しの早い判定。上の判定は揺れに強いが、歩き出しから 2〜3 秒遅れる。止まっていた位置から、
    # 直近の短い間の中央値が離れたら、先に歩き出したとみなす（離れ続けなければ取り消す）。
    start_window_s: float = 0.5   # 早い判定に使う、直近の測定の中央値の時間 [s]
    start_distance: float = 0.35  # 直近の中央値が、止まっていた位置からこれだけ離れたら歩き出しとみなす
                                  # [m]（リモコンが 1 m 先のときの値。遠いと距離に比例して大きくする。0 で使わない）
    start_confirm_s: float = 0.2  # 離れた状態がこれだけ続いたら歩き出しとみなす [s]
    heading_rate: float = math.radians(45)  # 人の向きを変える速さの上限 [rad/s]（急に向きを変えない）
    hold_radius: float = 0.4      # 人が止まっている間、位置の揺れがこれより小さければ目標を動かさない [m]
    face_person_deadband: float = math.radians(15)  # 待つとき、人の方向とのずれがこれより小さければ向き直さない
    heading_tau: float = 1.5      # 人の向きのならしの時定数 [s]（測った向きへ少しずつ寄せる）
    reverse_angle: float = math.radians(120)  # 歩く向きがこれ以上変わったら、引き返したとみなす
    heading_confirm_s: float = 0.0            # 歩行中の方向転換を確認してから反映するまで [s]
    heading_change_angle: float = math.radians(30)  # 確認待ちの対象になる向きの変化
    # Go2 の動き。高齢者のそばなので、穏やかに動く（後ろからついていく WalkConfig より控えめ）。
    max_speed: float = 1.2        # 並走の前進の上限 [m/s]（元気な高齢者の 1.0 m/s より少し速く。
                                  # 人の速さ + speed_margin がこれより遅ければ、そちらが上限）
    speed_margin: float = 0.3     # 並走の前進の速さは、人の速さ + これまで（max_speed は超えない）[m/s]。
                                  # 人が止まっていればこれが上限になる（想像以上に速く動かない）
    approach_max_speed: float = 1.5  # 回り込み（横の位置から離れていて、急いで向かうとき）の前進の上限 [m/s]
    wait_ahead: float = 1.5       # 人が止まったとき、横の位置よりこれだけ前に行き過ぎていても、そこで待つ [m]
    acc: float = 0.4              # 前進・横歩きの加速度の上限 [m/s^2]（減速は制限しない）
    max_turn: float = 0.6         # 旋回の速さの上限 [rad/s]


def side_config(env):
    """FOLLOW_SIDE（auto・left・right・behind、空なら auto）と FOLLOW_LEAD（人より前に出る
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


# 設定画面に出す追尾パラメータ。制御ループや通信断のしきい値は含めない。
FOLLOW_FIELDS = (
    ("旋回と接近（共通）", "walk", (
        ("turn_only", "旋回しながら前進できる方位差", "°", 5, 80),
        ("face_deadband", "旋回しない小さな方位差", "°", 0, 40),
        ("speed_gain", "距離に応じた前進の強さ", "1/s", 0.1, 2),
        ("turn_gain", "方位差に応じた旋回の強さ", "1/s", 0.1, 3),
        ("turn_acc", "旋回の加速度上限", "rad/s²", 0.1, 3),
    )),
    ("後ろから追尾", "walk", (
        ("max_speed", "最大前進速度", "m/s", 0.05, None),
        ("stop_distance", "リモコンまでの停止距離", "m", 0.7, 5),
        ("resume_margin", "再開するまでの追加距離", "m", 0, 2),
        ("acc", "前進の加速度上限", "m/s²", 0.05, 0.8),
        ("max_turn", "最大旋回速度", "rad/s", 0.05, None),
    )),
    ("横に並んで追尾", "side", (
        ("max_speed", "並走の最大前進速度（人の速さ＋上乗せでもこれを超えない）", "m/s", 0.05, None),
        ("approach_max_speed", "回り込み（横の位置へ急ぐとき）の最大前進速度", "m/s", 0.05, None),
        ("speed_margin", "並走で人の速さに上乗せできる前進の速さ", "m/s", 0.05, None),
        ("max_lateral", "最大横歩き速度", "m/s", 0.05, None),
        ("diagonal_limit", "前進と横歩きを同時にする角度の上限", "°", 0, 90),
        ("acc", "前進・横歩きの加速度上限", "m/s²", 0.05, 0.8),
        ("max_turn", "最大旋回速度", "rad/s", 0.05, None),
        ("offset", "リモコンから横に離れる距離", "m", 0.7, 5),
        ("lead", "リモコンより前に出る距離", "m", 0, 1),
        ("min_person", "リモコンに近づく動きを抑える距離", "m", 0.7, 5),
        ("switch_margin", "並ぶ左右を切り替える距離差（自動）", "m", 0, 3),
    )),
    ("横に並ぶ位置の切り替え", "side", (
        ("near", "並走に切り替える目標までの距離", "m", 0.2, 3),
        ("far", "並走から回り込みに戻る距離", "m", 0.3, 5),
        ("hold", "人が止まったときに横で待つ距離", "m", 0.05, 2),
        ("wait_ahead", "人が止まったとき、前に行き過ぎても待つ距離", "m", 0, 5),
        ("gain", "並走中に目標とのずれを詰める強さ", "1/s", 0.1, 2),
        ("face_person_deadband", "待機中に人へ向き直さない角度", "°", 0, 60),
    )),
    ("並走時のリモコン測位・方向転換", "side", (
        ("median_s", "測位を中央値でならす時間", "秒", 0.2, 5),
        ("velocity_s", "人の速度を推定する時間幅", "秒", 0.3, 5),
        ("walk_speed", "歩き出したと判断する速さ", "m/s", 0.05, 1),
        ("walk_confirm_s", "歩き出しを確認する時間", "秒", 0, 5),
        ("start_distance", "すぐ歩き出しと判断する移動量（1 m 先での値、0で使わない）", "m", 0, 2),
        ("start_window_s", "すぐ判断するときに測位をならす時間", "秒", 0.1, 2),
        ("start_confirm_s", "すぐ判断するまでに離れ続ける時間", "秒", 0, 2),
        ("hold_radius", "停止中に無視する位置の揺れ", "m", 0, 2),
        ("heading_rate", "推定した進行方向を変える速さの上限", "°/s", 5, 180),
        ("heading_tau", "推定した進行方向をならす時間", "秒", 0.1, 5),
        ("reverse_angle", "引き返しとみなす角度", "°", 60, 180),
        ("heading_confirm_s", "歩行中の方向転換を確認する時間（0で追加なし）", "秒", 0, 5),
        ("heading_change_angle", "確認待ちを使う方向変化の角度", "°", 5, 90),
    )),
)
FOLLOW_MODES = ("auto", "left", "right", "behind")


def follow_settings(walk, side):
    mode = "behind" if not side.side else "auto" if side.auto else "left" if side.side > 0 else "right"
    values = {"mode": mode, "walk": {}, "side": {}}
    for _, group, fields in FOLLOW_FIELDS:
        for name, _, unit, _, _ in fields:
            value = getattr(walk if group == "walk" else side, name)
            values[group][name] = round(math.degrees(value), 6) if unit in ("°", "°/s") else value
    return values


def follow_configs(values):
    mode = values.get("mode")
    if mode not in FOLLOW_MODES:
        raise ValueError("追尾する位置を選択してください")
    params = {"walk": {}, "side": {}}
    for _, group, fields in FOLLOW_FIELDS:
        supplied = values.get(group)
        if not isinstance(supplied, dict):
            raise ValueError("追尾設定の値を確認してください")
        for name, label, unit, low, high in fields:
            value = supplied.get(name)
            upper = sys.float_info.max if high is None else high
            if type(value) not in (int, float) or not low <= value <= upper:
                bounds = f"{low} {unit} 以上の有限値" if high is None else f"{low}〜{high} {unit}"
                raise ValueError(f"「{label}」は {bounds} で指定してください")
            params[group][name] = math.radians(value) if unit in ("°", "°/s") else float(value)
    walk = WalkConfig(**params["walk"])
    side = replace(side_config({"FOLLOW_SIDE": mode}), **params["side"])
    if walk.face_deadband >= walk.turn_only:
        raise ValueError("旋回しない方位差は、前進できる方位差より小さくしてください")
    if not side.hold < side.near < side.far:
        raise ValueError("横で待つ距離、並走に切り替える距離、回り込みに戻る距離の順に大きくしてください")
    if side.offset < side.min_person:
        raise ValueError("横に離れる距離は、リモコンに近づく動きを抑える距離以上にしてください")
    return walk, side


def default_lidar_settings(perception, *, enabled=False):
    return FollowLidarSettings(enabled=enabled, min_height_cm=perception.z_min * 100,
                               max_height_cm=perception.z_max * 100)


def load_follow_defaults(store, side, perception, *, gazebo=False):
    walk = WalkConfig()
    lidar = default_lidar_settings(perception, enabled=gazebo)
    try:
        saved = store.read()
    except OSError as exc:
        log.warning("保存した初期値を読み込めません。起動時の初期値を使います: %s", exc)
        return walk, side, lidar
    if "follow" in saved:
        try:
            if not isinstance(saved["follow"], dict):
                raise ValueError("追尾設定の形式が正しくありません")
            # 後から増えた項目は、保存したファイルになければ起動時の初期値を使う。
            values = dict(saved["follow"])
            for group, defaults in follow_settings(walk, side).items():
                if group != "mode" and isinstance(values.get(group), dict):
                    values[group] = {**defaults, **values[group]}
            walk, side = follow_configs(values)
        except ValueError as exc:
            log.warning("保存した追尾設定を使えません: %s", exc)
    if "lidar" in saved:
        try:
            tuned = FollowLidarSettings.model_validate(saved["lidar"])
            if tuned.min_height_cm > tuned.max_height_cm:
                raise ValueError("高さの下限は上限以下にしてください")
            lidar = tuned
        except ValueError as exc:
            log.warning("保存した LiDAR 設定を使えません: %s", exc)
    return walk, side, lidar


class PersonTracker:
    """UWB の測定から、人（リモコン）のオドメトリ座標の位置・進む向き・速さを推定する。ROS に依存しない。

    UWB の位置は、人が止まっていても数十 cm 揺れる。そのため
    - 位置は直近 median_s 秒の測定の中央値（とびとびの外れ値に強い）。
    - 速さは velocity_s 秒前の中央値からの移動。walk_speed 以上が walk_confirm_s 秒続いたら「歩いている」。
    - 向きは歩いている間だけ、その移動の向きへ heading_rate までの速さで近づける。止まれば変えない。
    - place（目標の基準にする位置）は、止まっている間は hold_radius より大きく動くまで変えない。
    """

    def __init__(self, cfg=SideConfig()):
        self.cfg = cfg
        self.reset()

    def reset(self):
        self.raw = deque()       # (時刻, x, y)：直近 median_s 秒の測定
        self.medians = deque()   # (時刻, x, y)：直近 velocity_s 秒の中央値
        self.position = None
        self.place = None
        self.heading = None
        self.velocity = (0.0, 0.0)
        self.walking = False
        self.moving_since = None
        self.heading_candidate = None  # (確認を始めた時刻, 測った進行方向)
        self.far_since = None    # 直近の中央値が止まっていた位置から離れ始めた時刻
        self.start = None        # 早い判定で歩き出したとみなした (時刻, 止まっていた位置)
        self.still_since = None  # 止まっている（歩いていない）とみなし始めた時刻
        self.anchor = None       # 早い判定で比べる、止まっていた位置
        self.distance = None     # 最後の測定での、Go2 からリモコンまでの距離 [m]
        self.time = None

    def update(self, now, position, distance=None, *, visual_velocity=None):
        """distance は Go2 からリモコンまでの距離 [m]（早い判定の移動量を、遠いほど大きくする）。"""
        cfg = self.cfg
        self.distance = distance
        self.raw.append((now, position[0], position[1]))
        while now - self.raw[0][0] > cfg.median_s:
            self.raw.popleft()
        x = float(np.median([r[1] for r in self.raw]))
        y = float(np.median([r[2] for r in self.raw]))
        self.position = (x, y)
        # 測定がまだ少ない（数個の中央値の）うちは揺れが大きいので、速さを求めるのに使わない。
        if now - self.raw[0][0] >= 0.8 * cfg.median_s:
            self.medians.append((now, x, y))
        while self.medians and now - self.medians[0][0] > cfg.velocity_s:
            self.medians.popleft()
        self.velocity = (0.0, 0.0)
        if self.medians:
            t0, x0, y0 = self.medians[0]
            span = now - t0
            if span >= 0.8 * cfg.velocity_s:
                self.velocity = ((x - x0) / span, (y - y0) / span)

        if visual_velocity == (0.0, 0.0):
            self.velocity = visual_velocity
            self.walking = False
            self.moving_since = self.start = self.far_since = self.anchor = self.heading_candidate = None
            if self.still_since is None or self.place is None:
                self.place = self.position
                self.still_since = now
            self.time = now
            return
        if visual_velocity is not None:
            self.velocity = visual_velocity

        if math.hypot(*self.velocity) >= cfg.walk_speed:
            self.moving_since = now if self.moving_since is None else self.moving_since
        else:
            self.moving_since = None
        confirmed = self.moving_since is not None and now - self.moving_since >= cfg.walk_confirm_s
        self._check_start(now, confirmed)
        self.walking = confirmed or self.start is not None
        if confirmed:
            self._update_heading(now)
        elif self.walking:
            # 早い判定の間は、長い間の速さはまだ小さく向きが定まらない。止まっていた位置から離れた向きを使う。
            fx, fy = self._recent_position(now)
            sx, sy = self.start[1]
            self._update_heading(now, math.atan2(fy - sy, fx - sx))
        else:
            self.heading_candidate = None
        if self.walking:
            # 中央値は median_s 秒の真ん中、つまり median_s / 2 秒前の位置。歩いている間は、その間に進んだ分を
            # 足して今の位置にする（速く歩く人ほど遅れが大きく、横の少し前に並べなくなる）。
            # ただし、直近 start_window_s 秒の中央値（とその間の遅れの分）より先へは出さない。人が止まると
            # 速さの推定はしばらく残るが、直近の中央値はすぐ止まるので、止まった所を大きく行き過ぎない。
            self.place = self._ahead(now, x, y)
        elif (self.place is None or self.still_since is None   # 止まった最初の測定では、足した分を戻す
              or math.hypot(x - self.place[0], y - self.place[1]) > cfg.hold_radius):
            self.place = self.position
        if self.walking:
            self.still_since = None
        elif self.still_since is None:
            self.still_since = now
        self.time = now

    def _ahead(self, now, x, y):
        """歩いている人の今の位置：長い間の中央値 (x, y) から、その遅れの分だけ進む向きに進める。"""
        cfg = self.cfg
        speed = math.hypot(*self.velocity)
        if speed <= 0.0:
            return x, y
        ux, uy = self.velocity[0] / speed, self.velocity[1] / speed
        fx, fy = self._recent_position(now)
        recent = (fx - x) * ux + (fy - y) * uy + speed * cfg.start_window_s / 2
        shift = max(0.0, min(speed * cfg.median_s / 2, recent))
        return x + ux * shift, y + uy * shift

    def _recent_position(self, now):
        """直近 start_window_s 秒の測定の中央値。"""
        recent = [r for r in self.raw if now - r[0] <= self.cfg.start_window_s]
        return float(np.median([r[1] for r in recent])), float(np.median([r[2] for r in recent]))

    def _check_start(self, now, confirmed):
        """早い判定で歩き出したか（self.start）を更新する。"""
        cfg = self.cfg
        if confirmed:
            self.start = self.far_since = None
            return
        if self.start is not None:
            # 長い間の速さでも動きが見えれば、確かめ終わるまで続ける。velocity_s たっても見えなければ、
            # 揺れか、一歩だけ動いたとして取り消す。
            if self.moving_since is None and now - self.start[0] >= cfg.velocity_s:
                self.start = None
            return
        # 止まってから median_s たつまでは、長い間の中央値（place）が人に追いついていないので使わない
        # （立ち止まった直後に、まだ歩いていると取り違えない）。
        if (cfg.start_distance <= 0 or self.place is None or self.still_since is None
                or now - self.still_since < cfg.median_s):
            self.far_since = self.anchor = None
            return
        # 比べる基準は、直近の中央値がそばにあったときの長い間の中央値（place は揺れで最大 hold_radius
        # ずれたまま止まるので使わない）。直近の中央値が離れ始めたら、基準は歩き出す前の位置のまま残す。
        # UWB は方向の揺れが大きく、遠いほど位置が大きく揺れる。移動量は 1 m 先の値で、距離に比例させる。
        threshold = cfg.start_distance * max(1.0, self.distance or 1.0)
        fx, fy = self._recent_position(now)
        x, y = self.position
        if self.anchor is None or math.hypot(fx - x, fy - y) < threshold / 2:
            self.anchor = self.position
        anchor = self.anchor
        if math.hypot(fx - anchor[0], fy - anchor[1]) < threshold:
            self.far_since = None
            return
        self.far_since = now if self.far_since is None else self.far_since
        if now - self.far_since >= cfg.start_confirm_s:
            self.start, self.far_since, self.anchor = (now, anchor), None, None

    def _update_heading(self, now, target=None):
        """人の向きを target（省略時は推定した速度の向き）へ近づける。"""
        cfg = self.cfg
        if target is None:
            target = math.atan2(self.velocity[1], self.velocity[0])
        if self.heading is None:
            self.heading = target
            return
        diff = math.atan2(math.sin(target - self.heading), math.cos(target - self.heading))
        if cfg.heading_confirm_s > 0 and abs(diff) >= cfg.heading_change_angle:
            candidate = self.heading_candidate
            if candidate is None or abs(math.remainder(target - candidate[1], math.tau)) >= cfg.heading_change_angle:
                candidate = self.heading_candidate = (now, target)
            if now - candidate[0] < cfg.heading_confirm_s:
                return
        else:
            self.heading_candidate = None
        dt = now - self.time
        # 引き返しが確認できたら、一気に向きを変える。
        change = diff if abs(diff) >= cfg.reverse_angle else _clamp(
            diff * min(1.0, dt / cfg.heading_tau), cfg.heading_rate * dt)
        self.heading = math.atan2(math.sin(self.heading + change), math.cos(self.heading + change))

    def speed_along(self, heading):
        """歩いている人の速さのうち、向き heading の成分（止まっていれば・後ろ向きは 0）[m/s]。"""
        if not self.walking:
            return 0.0
        return max(0.0, self.velocity[0] * math.cos(heading) + self.velocity[1] * math.sin(heading))


def _clamp(value, limit):
    return max(-limit, min(limit, value))


def walk_velocity(distance, bearing, walking, cfg=WalkConfig()):
    """UWB の距離・方向から (前進 [m/s], 旋回 [rad/s], 歩いているか) を求める。

    止まる距離に行き違いの幅（resume_margin）を持たせ、止まる・歩くを繰り返さないようにする。
    リモコンとの方向のずれが大きい間はその場で旋回する。後ろ・横へは動かない。
    """
    limit = cfg.stop_distance + (0.0 if walking else cfg.resume_margin)
    walking = distance > limit
    if not walking:
        return 0.0, 0.0, False
    turn = 0.0 if abs(bearing) < cfg.face_deadband else _clamp(cfg.turn_gain * bearing, cfg.max_turn)
    forward = 0.0
    if abs(bearing) < cfg.turn_only:
        forward = min(cfg.max_speed, cfg.speed_gain * (distance - cfg.stop_distance)) * math.cos(bearing)
    return max(0.0, forward), turn, walking


def _ramp_up(current, target, step):
    """target へ近づける。速くなる向きだけ step で制限し、遅くなる・止まる向きはすぐ従う。"""
    if current * target >= 0 and abs(target) > abs(current):
        return current + math.copysign(min(step, abs(target) - abs(current)), target)
    return target


def stand_steps(posture, code, classic_walk=True):
    """伏せ・おすわり・Standing Lock から立つ指令（classic_walk なら最後に ClassicWalk）。
    姿勢がわからなければ RuntimeError。"""
    if code == STAND_LOCK:
        steps = ACTIONS["stand"].sequence[1:]
    elif posture == SITTING:
        steps = ACTIONS["rise_sit"].sequence
    elif posture != LYING:
        raise RuntimeError("リモコンで Go2 を伏せさせてから立たせてください")
    else:
        steps = ACTIONS["stand"].sequence
    if not classic_walk and steps[-len(TO_CLASSIC):] == TO_CLASSIC:
        steps = steps[:-len(TO_CLASSIC)]
    return steps


class WalkToUwb:
    """このプログラムが UWB の位置へ Go2 を歩かせる。"""

    def __init__(self, link, positions, cfg=WalkConfig(), side=SideConfig(), *, gazebo_follow=False, vision=None):
        self.link = link
        self.positions = positions
        self.side_cfg = side
        self.person = PersonTracker(side)
        self.beside = False   # 人の横に並んで歩いているか（回り込んでいる間は False）
        self.facing_guess = None  # 人がまだ動いていないときに仮に使う人の向き
        self.waiting = False      # 人の横で止まり、人の方を向いているか
        self.face_person_status = None  # 向き直りのログは状態が変わったときだけ出す
        self.beside_side = None   # いま並んでいる側（1: 人の左、-1: 右）。追尾を始めてから決める
        self.avoid_side = 0       # 障害物を回り込む側。直進が空くまで優先する
        self.moved_from = None  # 回った量を数え始めたときの Go2 の位置
        self.cfg = cfg
        self.gazebo_follow = gazebo_follow
        self.vision = vision
        self.default_follow_configs = (cfg, side)
        self.heading = None  # 地図用：いま進もうとしている向き（オドメトリ座標の角度）
        self.goal = None     # 地図用：並ぼうとしている人の横の位置（オドメトリ座標）
        self.lock = threading.Lock()
        self.command_lock = threading.Lock()
        self.halt = threading.Event()
        self.standing_up = False
        self.stop_unconfirmed = False
        self.stop_epoch = 0
        self.moves = 0             # Go2 を動かす操作（追尾開始・立つ・座る・伏せる・見守りの旋回）の通し番号
        self.turning = False       # 見守りの旋回中か（turn_left）
        self.turn_result = None    # 最後の旋回："done"・"error"・"stopped"（None はまだ無い・旋回中）
        self.turn_thread = None
        self.owner = None
        self.fall_owner = None    # 追尾停止後も、検知時の写真と返事を同じ確認として扱う
        self.fall_paused = False  # 自動で動かさず、追尾開始ボタンからの再開を待つ
        self.thread = None
        self.fault = None
        self.message = ""
        self.notice = ""          # ClassicWalk に入らなかったときの注意（message の後に出す）
        self.velocity = (0.0, 0.0, 0.0)
        self.walking = False
        self.turn_budget_used = 0.0
        self.progress_distance = math.inf
        self.classic_check = 0.0   # 次に ClassicWalk かを見るまでの秒数
        self.classic_resend = 0.0  # 次に ClassicWalk を送り直してよいまでの秒数
        self.classic_walk = True

    def set_follow_configs(self, walk, side, store=None):
        with self.lock:
            if self.owner is not None or self.standing_up or self.stop_unconfirmed:
                raise RuntimeError("追尾を停止し、Go2 が止まってから設定を適用してください")
            if store is not None:
                store.save("follow", follow_settings(walk, side))
                self.default_follow_configs = (walk, side)
            self.cfg, self.side_cfg = walk, side
            self.person = PersonTracker(side)
            self.goal = self.heading = None

    def start(self, owner, stop_epoch=None, *, manual=False):
        with self.lock:
            if stop_epoch is not None and self.stop_epoch != stop_epoch:
                raise RuntimeError(STOPPED)
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.fall_paused and not manual:
                raise RuntimeError(FALL_PAUSED)
            if self.owner is not None:
                raise RuntimeError("追尾を開始済みです")
            if self.standing_up:
                raise RuntimeError("Go2 が立ち上がるまで待ってください")
            self._end_turn()
            check_robot(self.link)
            if self.positions.measurement() is None:
                raise RuntimeError("UWB リモコンの測位が届いていません")
            if owner.is_set():
                raise RuntimeError("ブラウザとの通信が途切れました")
            self.moves += 1
            self.fall_paused = False
            self.fall_owner = None
            self.owner = owner
            self.fault = None
            self.message = "追尾を始めます"
            self.notice = ""
            self.velocity = (0.0, 0.0, 0.0)
            self.walking = False
            self.turn_budget_used = 0.0
            self.progress_distance = math.inf
            self.moved_from = None
            self.person.reset()
            if self.vision is not None:
                self.vision.reset()
            self.beside = False
            self.facing_guess = None
            self.waiting = False
            self.face_person_status = None
            self.beside_side = None
            self.avoid_side = 0
            self.halt.clear()
            self.thread = threading.Thread(target=self._run, name="go2-walk-to-uwb", daemon=True)
            self.thread.start()

    def stand(self, stop_epoch=None):
        """stop_epoch：それから止める操作があったら立たない（声の「来て」のあとに「止まる」を押したとき）。"""
        with self.lock:
            if stop_epoch is not None and self.stop_epoch != stop_epoch:
                raise RuntimeError(STOPPED)
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if stop_epoch is not None and self.fall_paused:
                raise RuntimeError(FALL_PAUSED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError(BUSY_WITH_OTHER)
            self._end_turn()
            check_robot_state(self.link)
            posture = self.link.posture()
            code = self.link.error_code()
            if posture == STANDING:
                if (code == CLASSIC) == self.classic_walk:
                    return "Go2 は立っています"
                steps = TO_CLASSIC if self.classic_walk else ()
                done = "Go2 を ClassicWalk にしました" if self.classic_walk else "Go2 は立っています"
            else:
                steps, done = stand_steps(posture, code, self.classic_walk), "Go2 が立ちました"
            self.halt.clear()
            self.moves += 1
            self.standing_up = True
        try:
            for api, delay in steps:
                check_robot_state(self.link)
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    raise RuntimeError("立ち上がりの指令を中断しました")
            check_robot(self.link)
            if not self.classic_walk:
                self._switch_classic(False)
                return done
            return done if self.link.error_code() == CLASSIC else f"{done}。{CLASSIC_NOT_ENTERED}"
        finally:
            with self.lock:
                self.standing_up = False

    def set_walk_mode(self, mode):
        classic = mode == "classic"
        with self.lock:
            if self.owner is not None or self.standing_up or self.stop_unconfirmed:
                raise RuntimeError("追尾や姿勢変更が終わってから歩行モードを切り替えてください")
            # 人の操作が先：見守りの旋回を止め、止まったかを見る前に数える（見守りがすぐ回り直さないように）
            self._end_turn()
            self.moves += 1
            check_robot(self.link)
            if not self.positions.stationary_after():
                raise RuntimeError("Go2 が立って止まってから歩行モードを切り替えてください")
            self.halt.clear()
            self.standing_up = True
        try:
            self._switch_classic(classic)
            with self.lock:
                if self.halt.is_set():
                    raise RuntimeError("歩行モードの切り替えを中断しました")
                self.classic_walk = classic
            return "ClassicWalk を選択しました" if classic else "ClassicWalk を解除しました"
        finally:
            with self.lock:
                self.standing_up = False

    def _switch_classic(self, classic):
        if (self.link.error_code() == CLASSIC) != classic:
            if not self._send_motion(Command(CLASSIC_WALK, {"data": classic})) or self.halt.wait(CLASSIC_WAIT_S):
                raise RuntimeError("歩行モードの切り替えを中断しました")
            check_robot(self.link)
            if (self.link.error_code() == CLASSIC) != classic:
                raise RuntimeError(CLASSIC_NOT_ENTERED if classic else "ClassicWalk の解除を確認できませんでした")

    def sit(self, *, from_lying=False):
        """Go2 を座らせる。姿勢ボタンからは、伏せていても立ち上がって座る。"""
        with self.lock:
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError(BUSY_WITH_OTHER)
            self._end_turn()
            check_robot_state(self.link)
            posture = self.link.posture()
            rise = ()
            if posture == SITTING:
                return "Go2 は座っています"
            if posture == LYING:
                if not from_lying:
                    return "Go2 は伏せています"
                rise = ACTIONS["stand"].sequence
                if rise[-len(TO_CLASSIC):] == TO_CLASSIC:
                    rise = rise[:-len(TO_CLASSIC)]
                if self.link.error_code() == STAND_LOCK:
                    rise = rise[1:]
            elif posture != STANDING:
                raise RuntimeError("Go2 の姿勢がわからないため座らせません")
            self.halt.clear()
            self.moves += 1
            self.standing_up = True
        try:
            if posture == LYING:
                for api, delay in rise:
                    check_robot_state(self.link)
                    if not self._send_motion(Command(api)) or self.halt.wait(delay):
                        raise RuntimeError("座る指令を中断しました")
                check_robot(self.link)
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
                raise RuntimeError(BUSY_WITH_OTHER)
            self._end_turn()
            check_robot_state(self.link)
            posture = self.link.posture()
            if posture == LYING:
                return "Go2 は伏せています"
            if posture == SITTING:
                rise = ACTIONS["rise_sit"].sequence
                if rise[-len(TO_CLASSIC):] == TO_CLASSIC:   # すぐ伏せるので ClassicWalk には入れない
                    rise = rise[:-len(TO_CLASSIC)]
                steps = rise + ACTIONS["lie_down"].sequence
            elif posture == STANDING:
                steps = ACTIONS["lie_down"].sequence
            else:
                raise RuntimeError("Go2 の姿勢がわからないため伏せさせません")
            self.halt.clear()
            self.moves += 1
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

    def turn_left(self, degrees, expect_moves=None):
        """見守りの見回し：追尾していない Go2 をその場で左に degrees 度回す（裏のスレッドで）。
        伏せ・おすわりなら、立ってから回る。

        追尾・立ち上がり・旋回の最中か、expect_moves が今の moves と違えば（間に人の操作があった）
        回らずに False。Go2 の様子で回れなければ RuntimeError。回し始めたら True。
        追尾開始・立つ・座る・伏せるは、旋回を止めてから行う（人の操作が先）。止める操作（stop）は
        halt で旋回も止める。旋回のスレッドは self.lock を取らない（_end_turn が待つので）。"""
        with self.lock:
            if self.fall_paused or self.owner is not None or self.standing_up or self.turning:
                return False
            if expect_moves is not None and self.moves != expect_moves:
                return False
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            check_robot_state(self.link)
            posture = self.link.posture()
            stand = () if posture == STANDING else stand_steps(posture, self.link.error_code(), self.classic_walk)
            self.halt.clear()
            self.moves += 1
            self.turning = True
            self.turn_result = None
            self.turn_thread = threading.Thread(target=self._run_turn, args=(degrees, stand),
                                                name="go2-watch-turn", daemon=True)
            self.turn_thread.start()
            return True

    def _end_turn(self):
        """見守りの旋回中なら止めて、終わるのを待つ。self.lock の中で呼ぶ。"""
        thread = self.turn_thread
        if thread is None or not thread.is_alive():
            return
        self.halt.set()
        thread.join()
        self._send_stop()

    def _run_turn(self, degrees, stand):
        executor = Executor(ACTIONS)
        executor.load([Step("turn_left", degrees)])
        result = "error"
        try:
            for api, delay in stand:
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    break
            if not self.halt.is_set():
                check_robot(self.link)
            while executor.busy and not self.halt.is_set():
                # その場の旋回は /sportmodestate の向きだけで測る（障害物の判定 BLOCKED は前進にだけ効く）。
                # link.reading は使わない：追尾のページの RosLink は LiDAR を購読しないので、シミュレーション
                # （PC が判定する）では、いつも途切れになり、15 秒で中止してしまう
                env = CLEAR if self.link.state_fresh(time.time()) else SENSOR_LOST
                for command in executor.tick(time.monotonic(), env, self.link.pose()):
                    if not self._send_motion(command):
                        break
                if executor.busy:
                    self.halt.wait(CONTROL_PERIOD)
            if self.halt.is_set():
                result = "stopped"
            elif any(e.startswith("完了") for e in executor.events):
                result = "done"
            else:
                log.info("見守りの旋回を終えられませんでした: %s", executor.events[-1] if executor.events else "")
        except RuntimeError as exc:
            log.info("見守りの旋回を終えられませんでした: %s", exc)
        except Exception:
            log.exception("見守りの旋回で異常が起きました")
        finally:
            if result != "done" and not self.halt.is_set():
                try:
                    self._send_stop()
                except RuntimeError as exc:
                    log.error("%s", exc)
            self.turn_result = result
            self.turning = False

    def _run(self):
        try:
            if self.classic_walk:
                self._enter_classic()
            else:
                self._switch_classic(False)
            while not self.halt.wait(CONTROL_PERIOD):
                self._tick(CONTROL_PERIOD)
        except RuntimeError as exc:
            self.fault = str(exc)
            log.warning("追尾中に制御を停止しました: %s", exc)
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
        pose = self.link.pose()
        previous = self.velocity
        bridging = measured is None and any(previous)
        if bridging:
            measured = self.positions.measurement_during_gap(pose)
        settings = self.positions.lidar_settings
        use_lidar = settings is not None and settings.enabled
        visual = None
        face_person = False
        if self.vision is not None:
            if measured is not None and pose is not None and not bridging:
                visual = self.vision.observe(pose, *measured, stopped=self.waiting or not self.walking)
            else:
                self.vision.reset()
        if measured is None:
            self.heading = None
            self.avoid_side = 0
            target = (0.0, 0.0, 0.0)
            self.walking = False
            self.message = "UWB リモコンを見失いました。止まって待っています"
        else:
            distance, bearing = measured
            beside = self.side_cfg.side and pose is not None and (not bridging or self.person.place is not None)
            if beside:
                target, progress = self._steer_beside(distance, bearing, pose, update_person=not bridging, visual=visual)
                face_person = self.waiting
                stopping_gap = self.side_cfg.near / 2
            else:
                if visual is not None and visual.velocity == (0.0, 0.0) and not self.walking:
                    face_person = True
                    off = angle_difference(visual.direction, pose[2])
                    forward = 0.0
                    turn = 0.0 if abs(off) < self.cfg.face_deadband else _clamp(self.cfg.turn_gain * off, self.cfg.max_turn)
                    self.heading = visual.direction
                    self.message = "カメラで確認した相手の方を向いて待っています"
                else:
                    forward, turn = self._steer(distance, bearing)
                target, progress = (forward, 0.0, turn), distance
                stopping_gap = self.cfg.stop_distance
            if use_lidar and any(target):
                travel = FOLLOW_AVOID.detour_free if progress is None else progress - stopping_gap
                target = self._route_around_lidar(target, travel, pose, distance, bearing)
            if bridging and any(target):
                x, y, turn = target
                speed = math.hypot(x, y)
                scale = UWB_GAP_MAX_SPEED / speed if speed > UWB_GAP_MAX_SPEED else 1.0
                target = (x * scale, y * scale, _clamp(turn, UWB_GAP_MAX_TURN))
                self.message = f"UWB の再受信を待ちながら低速で追尾しています。{self.message}"
        acc = self.side_cfg.acc if self.side_cfg.side else self.cfg.acc
        x, y, turn = target
        if (use_lidar or self.side_cfg.diagonal_limit < math.pi / 2) and (x or y):
            # 前後・左右を同じ割合で加速し、選んだ方向からずれないようにする。
            speed = math.hypot(x, y)
            along = max(0.0, (previous[0] * x + previous[1] * y) / speed)
            scale = _ramp_up(along, speed, acc * dt) / speed
            vx, vy = x * scale, y * scale
        else:
            vx, vy = _ramp_up(previous[0], x, acc * dt), _ramp_up(previous[1], y, acc * dt)
        velocity = (vx, vy, _ramp_up(previous[2], turn, self.cfg.turn_acc * dt))
        if measured is not None:
            self._count_turn(progress, pose, abs(turn) * dt)
        if (vx, vy) == (0.0, 0.0) and previous[:2] != (0.0, 0.0):
            log.info("追尾の前進・横移動を停止: %s（旋回指令 %.2f rad/s）", self.message, velocity[2])
        self.velocity = velocity
        rotation_sent = False
        if any(self.velocity):
            parameters = {axis: round(value, 3) for axis, value in zip("xyz", self.velocity)}
            if self.gazebo_follow:
                parameters["gazebo_follow"] = True
            sent = self._send_motion(Command(MOVE, parameters))
            rotation_sent = bool(sent and turn and parameters["z"])
        elif any(previous):
            self._send_stop()
        face_status = ("turning" if rotation_sent else "waiting") if face_person else None
        if face_status != self.face_person_status:
            if face_status == "turning":
                log.info("利用者への向き直り: 旋回指令を送信しました（%.3f rad/s）", parameters["z"])
            elif face_status == "waiting":
                log.info("利用者への向き直り: 向き確認中。新しい旋回指令はありません")
            else:
                log.info("利用者への向き直り: 向き確認を終了しました")
            self.face_person_status = face_status
        if self.classic_walk:
            self._keep_classic(dt)

    def _route_around_lidar(self, target, travel, pose, distance, bearing):
        points = self.positions.obstacles()
        if points is None:
            self.heading = None
            self.message = "LiDAR 点群を受信できないため、止まって待っています"
            return 0.0, 0.0, 0.0
        x, y, turn = target
        if not (x or y):
            return target
        direct = math.atan2(y, x)
        heading, free, self.avoid_side = choose_heading(points, direct, travel, self.avoid_side,
                                                        FOLLOW_AVOID, forward_only=True)
        if heading is not None and heading != direct:
            speed = math.hypot(x, y)
            x, y = max(0.0, speed * math.cos(heading)), speed * math.sin(heading)
            # 横歩きの上限に合わせ、回避方向を保ったまま必要な分だけ落とす。
            if abs(y) > self.side_cfg.max_lateral:
                scale = self.side_cfg.max_lateral / abs(y)
                x, y = x * scale, y * scale
            if self.side_cfg.side:
                x, y, _ = self._keep_off_person((x, y, turn), distance, bearing)
            free = free_length(points, math.atan2(y, x), FOLLOW_AVOID) if (x or y) else 0.0
            if free > FOLLOW_AVOID.min_free:
                if pose is not None:
                    self.heading = pose[2] + math.atan2(y, x)
                self.message = "LiDAR で空いている方向へ回り込んでいます"
        if heading is None or free <= FOLLOW_AVOID.min_free:
            self.heading = None
            self.message = "LiDAR で通れる方向が見つからないため、止まって待っています"
            return 0.0, 0.0, 0.0
        # 点群の鮮度ぶんの反応距離と、減速して止まるまでの距離を空きの中に収める。
        reaction = FOLLOW_BRAKE_DECEL * CLOUD_FRESH_S
        limit = math.sqrt(reaction ** 2 + 2 * FOLLOW_BRAKE_DECEL * (free - FOLLOW_AVOID.min_free)) - reaction
        speed = math.hypot(x, y)
        if limit < speed:
            scale = limit / speed
            return x * scale, y * scale, turn
        return x, y, turn

    def _enter_classic(self):
        """追尾の前：ClassicWalk でなければ送って CLASSIC_WAIT_S 待ち、確かめる。入らなくても追尾は続ける。"""
        self.classic_check, self.classic_resend = CLASSIC_CHECK_S, 0.0
        if self.link.error_code() == CLASSIC:
            return
        self.message = "ClassicWalk に切り替えています"
        if not self._send_motion(Command(CLASSIC_WALK)) or self.halt.wait(CLASSIC_WAIT_S):
            return
        self.classic_resend = CLASSIC_RESEND_S
        if self.link.error_code() != CLASSIC:
            self.notice = CLASSIC_NOT_ENTERED
            log.warning("%s", CLASSIC_NOT_ENTERED)

    def _keep_classic(self, dt):
        """追尾の間：CLASSIC_CHECK_S ごとに見て、ClassicWalk でなければ送り直す（CLASSIC_RESEND_S に 1 回まで）。"""
        self.classic_check -= dt
        self.classic_resend -= dt
        if self.classic_check > 1e-6:
            return
        self.classic_check = CLASSIC_CHECK_S
        code = self.link.error_code()
        if code == CLASSIC:
            self.notice = ""
        elif self.classic_resend <= 1e-6:
            self.classic_resend = CLASSIC_RESEND_S
            log.info("ClassicWalk でない（error_code %s）ので、ClassicWalk を送り直します", code)
            self._send_motion(Command(CLASSIC_WALK))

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

    def _steer(self, distance, bearing, cfg=None, goal="リモコン"):
        """目標（既定はリモコン）の距離・方向から前進と旋回の速度を決める。"""
        cfg = cfg or self.cfg
        self.heading = None
        forward, turn, self.walking = walk_velocity(distance, bearing, self.walking, cfg)
        if not self.walking:
            self.message = f"リモコンのそばで待っています（{distance:.1f} m）"
            return forward, turn

        pose = self.link.pose()
        if pose is not None:
            self.heading = pose[2] + bearing
        self.message = (f"{goal}へ向き直しています（方位差 {abs(math.degrees(bearing)):.0f}°）"
                        if not forward and turn else
                        f"{goal}への追尾指令を送っています（残り {distance:.1f} m）")
        return forward, turn

    def _steer_beside(self, distance, bearing, pose, *, update_person=True, visual=None):
        """人（リモコン）の横に並ぶ速度 (前進, 横, 旋回) と、横の位置までの距離（並んでいれば None）。

        人の位置と進む向きをオドメトリ座標で推定し、その横 offset [m] の位置を目標にする。
        遠ければ、その位置へ向きを変えてから歩く。
        近ければ、人の進む向きを向き、人の速さに合わせて前・横へ歩いてずれを詰める。
        人が止まって横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        """
        sc = self.side_cfg
        x, y, yaw = pose
        person = (x + distance * math.cos(yaw + bearing), y + distance * math.sin(yaw + bearing))
        if update_person:
            self.person.update(time.monotonic(), person, distance,
                               visual_velocity=visual.velocity if visual is not None else None)
        px, py = self.person.place
        # 人がまだ動いていなければ、追尾を始めたときの Go2 から人へ向かう向きを人の向きとみなす
        # （毎回求め直すと、Go2 が動くたびに目標が人のまわりを回ってしまう）。
        if self.facing_guess is None:
            self.facing_guess = math.atan2(py - y, px - x)
        facing = self.person.heading if self.person.heading is not None else self.facing_guess

        def goal(side):
            return (px - side * sc.offset * math.sin(facing) + sc.lead * math.cos(facing),
                    py + side * sc.offset * math.cos(facing) + sc.lead * math.sin(facing))

        # 並ぶ側：近いほう。決めた側は、反対側が switch_margin 以上近くなるまで変えない
        # （左右に迷わない）。人が向きを変えたときは、並ぶ位置が人のまわりを回る前に近い側へ移る。
        if not sc.auto:
            self.beside_side = sc.side
        else:
            gaps = {side: math.hypot(goal(side)[0] - x, goal(side)[1] - y) for side in (1, -1)}
            if self.beside_side is None:
                self.beside_side = min(gaps, key=gaps.get)
            elif gaps[-self.beside_side] < gaps[self.beside_side] - sc.switch_margin:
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
            # 横の位置の手前（near の半分）で並ぶ動きに切り替わるので、そこまでは止まらずに歩く。
            # 回り込み：早く並走に入れるよう、急いで横の位置へ行く。人が歩いていれば、その速さ（Go2 の向きの成分）を
            # 足して、並走のときより速く動いてよい（上限は approach_max_speed だけ）。
            approach = replace(self.cfg, stop_distance=sc.near / 2, resume_margin=0.0,
                               max_speed=sc.approach_max_speed, max_turn=sc.max_turn)
            self.walking = True
            # 歩き続ける人に対しては、小さな方位の変化で前進を打ち切らず、横を向くまで徐々に絞る。
            steering_cfg = replace(approach, turn_only=math.pi / 2) if self.person.walking else approach
            forward, turn = self._steer(gap, gap_bearing, steering_cfg, goal=f"人の{where}横")
            if forward > 0 and self.person.walking:
                forward = min(sc.approach_max_speed, forward + self.person.speed_along(yaw))
                if abs(gap_bearing) > approach.turn_only:
                    forward *= (math.pi / 2 - abs(gap_bearing)) / (math.pi / 2 - approach.turn_only)
            return self._keep_off_person((forward, 0.0, turn), distance, bearing), gap

        speed = self.person.speed_along(facing)
        wx = speed * math.cos(facing) + sc.gain * ex
        wy = speed * math.sin(facing) + sc.gain * ey
        forward = max(0.0, min(self._speed_limit(), c * wx + s * wy))
        lateral = _clamp(-s * wx + c * wy, sc.max_lateral)
        turn_error = math.atan2(math.sin(facing - yaw), math.cos(facing - yaw))
        turn = 0.0 if abs(turn_error) < self.cfg.face_deadband else _clamp(
            self.cfg.turn_gain * turn_error, sc.max_turn)
        self.heading = facing
        self.walking = True
        # 人が止まり、横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        # 人が歩き出すか、横の位置から離れたら、また人と同じ向きで並んで歩く。
        # 止まったと分かるまでに 2 秒ほどかかり、その間に横の位置より前へ行き過ぎることがある。Go2 は後ろへ
        # 下がらないので、横のずれが小さく、前への行き過ぎが wait_ahead までなら、その場で待つ。
        ahead = -(ex * math.cos(facing) + ey * math.sin(facing))
        side_gap = abs(-ex * math.sin(facing) + ey * math.cos(facing))

        def arrived(limit):
            return gap < limit or (0.0 < ahead <= sc.wait_ahead and side_gap < limit)
        if self.waiting:
            self.waiting = not self.person.walking and arrived(2 * sc.hold)
        else:
            self.waiting = not self.person.walking and arrived(sc.hold)
        if self.waiting:
            # 測った方向は揺れるので、ならした人の位置の方を向く。少しのずれでは向き直さない。
            to_person = visual.direction if visual is not None else math.atan2(py - y, px - x)
            off = angle_difference(to_person, yaw)
            self.heading = to_person
            turn = 0.0 if abs(off) < sc.face_person_deadband else _clamp(
                self.cfg.turn_gain * off, sc.max_turn)
            self.walking = turn != 0.0
            if visual is not None:
                self.message = f"人の{where}横で、カメラで確認した相手の方を向いて待っています"
            else:
                self.message = (f"人の{where}横で止まり、人の方を向いています。カメラの映像で確認してください"
                                if turn else
                                f"人の{where}横で、人の方を向いて待っています（リモコンまで {distance:.1f} m）")
            return (0.0, 0.0, turn), None
        self.message = f"人の{where}横を歩いています（リモコンまで {distance:.1f} m）"
        limit_diagonal = sc.diagonal_limit < math.pi / 2
        max_slope = math.tan(sc.diagonal_limit)
        if limit_diagonal and forward > 0:
            lateral = _clamp(lateral, forward * max_slope)
        forward, lateral, turn = self._keep_off_person((forward, lateral, turn), distance, bearing)
        if limit_diagonal and forward > 0 and abs(lateral) > forward * max_slope + 1e-9:
            # 人に近づかないための速度補正で斜め角度を超えたら、平行移動は見送る。
            forward = lateral = 0.0
        return (forward, lateral, turn), None

    def _speed_limit(self):
        """並走の前進の上限：人の速さ + speed_margin（max_speed は超えない）[m/s]。"""
        sc = self.side_cfg
        speed = math.hypot(*self.person.velocity) if self.person.walking else 0.0
        return min(sc.max_speed, speed + sc.speed_margin)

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
            return f"{self.message}。{self.notice}" if self.notice else self.message

    def pause_for_fall(self, owner):
        return self.stop(owner, confirm=True, for_fall=True)

    def stop(self, owner=None, *, confirm=False, for_fall=False):
        with self.lock:
            if owner is not None and self.owner is not owner:
                return False
            if for_fall:
                self.fall_paused = True
                self.fall_owner = owner
            elif owner is None:
                self.fall_owner = None
            if owner is None or for_fall:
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


class WatchMotion:
    """見守り（voice_ltl.watch.Watch）が、追尾（WalkToUwb）と分け合う Go2 を回すための窓口。"""

    def __init__(self, track):
        self.track = track

    def stop_count(self):
        """止める操作（画面の「止まる」・「止まって」）の回数。"""
        return self.track.stop_epoch

    def generation(self):
        return self.track.moves

    def status(self):
        t = self.track
        if t.owner is not None or t.standing_up or t.turning or getattr(t, "fall_paused", False) is True:
            return "busy"
        return t.turn_result or "idle"

    def turn_left(self, degrees, expect_gen):
        if not self.track.turn_left(degrees, expect_moves=expect_gen):
            return None
        return self.track.moves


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
        reported_error = None
        while not self._halt.wait(period):
            try:
                with self._lock:
                    self._link.spin_once()
                if reported_error is not None:
                    log.info("ROS の受信監視で異常が解消しました: %s", reported_error)
                    reported_error = None
            except RuntimeError as exc:
                self._error = exc
                if str(exc) != reported_error:
                    reported_error = str(exc)
                    log.warning("ROS の受信監視で異常を検出しました: %s", reported_error)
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

    def __init__(self, tag, human=None):
        self.tag = tag
        self.human = human

    def place(self, x, y):
        if self.human is not None:
            result = self.human.move_human("place", x=x, y=y)
            return result["x"], result["y"]
        return self.tag.place(x, y)


def create_follow_app(track, page_port, positions, sim=None, camera=None, transcribe=None, fall=None,
                      watch=None, *, settings_store=None, vision=None):
    """transcribe：声を文字にする VoiceListener（ただの関数なら VoiceListener に包む）。None なら声の操作なし。
    fall：倒れの確かめ（follow_fall.FallCheck）。あれば、その API と、返事を待つ間の声の扱いを足す。
    watch：家の中の見守り（watch.Watch）。あれば /watch の画面と API を足す。"""
    voice = transcribe if transcribe is None or isinstance(transcribe, VoiceListener) else VoiceListener(transcribe)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalOnly, page_port=page_port)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    sim_human = sim is not None and sim.human is not None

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
        flags = {"control": "own", "sim": sim is not None, "camera": camera is not None,
                 "voice": voice is not None, "fall": fall is not None, "watch": watch is not None}
        if sim_human:
            flags["sim_human"] = True
        return flags

    @app.get("/api/follow-settings")
    def get_follow_settings():
        with track.lock:
            settings = follow_settings(track.cfg, track.side_cfg)
            defaults = follow_settings(*track.default_follow_configs)
        return {"settings": settings, "defaults": defaults, "fields": FOLLOW_FIELDS}

    def store_for(save_default):
        if save_default and settings_store is None:
            raise HTTPException(503, "初期値の保存先が設定されていません")
        return settings_store if save_default else None

    @app.put("/api/follow-settings")
    def put_follow_settings(values: dict, save_default: bool = False):
        try:
            walk, side = follow_configs(values)
            track.set_follow_configs(walk, side, store_for(save_default))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            log.warning("追尾設定を保存できません: %s", exc)
            raise HTTPException(500, "追尾設定を保存できません。保存先を確認してください") from exc
        return follow_settings(walk, side)

    @app.get("/api/lidar-settings")
    def lidar_settings():
        if positions.lidar_settings is None:
            raise HTTPException(404, "LiDAR を購読していません")
        with track.lock:
            return {"settings": positions.lidar_settings, "defaults": positions.lidar_defaults}

    @app.put("/api/lidar-settings")
    def update_lidar_settings(settings: FollowLidarSettings, save_default: bool = False):
        if positions.lidar_settings is None:
            raise HTTPException(404, "LiDAR を購読していません")
        if settings.min_height_cm > settings.max_height_cm:
            raise HTTPException(422, "高さの下限は上限以下にしてください")
        with track.lock:
            if track.owner is not None or track.standing_up or track.stop_unconfirmed:
                raise HTTPException(409, "追尾を停止し、Go2 が止まってから設定を適用してください")
            store = store_for(save_default)
            if store is not None:
                try:
                    store.save("lidar", settings.model_dump())
                except OSError as exc:
                    log.warning("LiDAR 設定を保存できません: %s", exc)
                    raise HTTPException(500, "LiDAR 設定を保存できません。保存先を確認してください") from exc
                positions.lidar_defaults = settings
            positions.lidar_settings = settings
        return settings

    @app.get("/api/camera")
    def camera_image(detections: bool = False):
        headers = {"Cache-Control": "no-store"}
        frame = None
        if detections and vision is not None:
            frame, overlay = vision.camera_overlay()
            headers["X-Video-Detections"] = json.dumps(overlay, separators=(",", ":"))
        if frame is None and camera is not None:
            frame = camera.latest()
        if frame is None:
            return HttpResponse(status_code=204, headers=headers)
        _, kind, data = frame
        return HttpResponse(content=data, media_type=kind, headers=headers)

    if voice is not None:
        @app.get("/api/voice/state")
        def voice_state():
            """音声認識のモデルが使えるか（"loading"・"ready"・"failed"）。ページがマイクの欄に出す。"""
            return JSONResponse({"state": voice.state}, headers={"Cache-Control": "no-store"})

    def stop_by_voice():
        """停止を確認し、予期しないエラーも停止未確認として返す。"""
        try:
            track.stop(confirm=True)
        except RuntimeError:
            raise
        except Exception as exc:
            log.exception("「止まって」で止めるときに思わぬ異常が起きました")
            raise RuntimeError(STOP_UNCONFIRMED) from exc

    @app.post("/api/voice")
    async def hear_voice(request: Request, after_stop: bool = False, voice_stop: bool = True):
        """話した区間の音声を書き起こし、止める（座る）か、立って追尾を始めるかを決める。

        止める指示は、ここで追尾を止めて座らせる。始める指示は、ここで立たせるだけで、
        追尾はページが /ws/follow で始める（ブラウザが見ている間だけ動くように）。
        区間を録り始めてから止める操作があったら（after_stop：ページが知らせる、またはここで受けてから）、
        始める指示では立たせない。
        音声認識のモデルがまだ・もう使えない、文字にできないときは、何もせずに文を返す（200。model に
        モデルの様子を付ける）。
        """
        if voice is None:
            return JSONResponse({"message": VOICE_OFF}, status_code=503)
        stop_epoch = track.stop_epoch
        # 「大丈夫ですか？」の返事を受ける間に届いた声は、書き起こしの間に時間切れになっても返事として扱う
        reply = fall is not None and await run_in_threadpool(fall.listening)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_VOICE_BYTES:
                return JSONResponse({"message": VOICE_TOO_LONG}, status_code=413)
        heard = await run_in_threadpool(voice.hear, bytes(body))
        if "error" in heard:
            return {"text": "", "intent": None, "message": heard["error"], "model": voice.state}
        text = heard["text"]
        if reply or (fall is not None and await run_in_threadpool(fall.listening)):
            # 返事を受ける間は、聞こえた言葉をすべて返事として扱う。
            # 倒れた人の「待って、助けて」で見守りを中断しない。
            verdict = await run_in_threadpool(fall.hear, text)
            return {"text": text, "intent": None, "message": reply_message(verdict)}
        intent = voice_intent(text)
        if intent == VOICE_STOP and not voice_stop:
            log.info("音声操作: 音声停止がオフのため、停止指示を実行しませんでした")
            return {"text": text, "intent": None, "message": "音声停止はオフです"}
        result = {"text": text, "intent": intent}
        try:
            if intent == VOICE_STOP:
                log.info("音声操作: 停止として認識しました。追尾を止めておすわりします")
                await run_in_threadpool(stop_by_voice)
                log.info("音声操作: Go2 の停止を確認しました")
                result["message"] = await run_in_threadpool(track.sit)
                log.info("音声操作: %s", result["message"])
            elif intent == VOICE_COME and track.owner is not None:
                result["message"] = "もう追尾しています"
            elif intent == VOICE_COME:
                if after_stop:
                    raise RuntimeError(STOPPED)
                result["message"] = await run_in_threadpool(track.stand, stop_epoch)
            else:
                result["message"] = (f"「{text}」は追尾の指示ではありません" if text
                                     else "声が聞き取れませんでした")
        except RuntimeError as exc:
            log.warning("音声操作を完了できませんでした（指示=%s）: %s", intent, exc)
            result["message"] = str(exc)
            return JSONResponse(result, status_code=409)
        return result

    def posture_response(action, operation):
        log.info("画面操作: %sを要求しました", operation)
        try:
            message = action()
        except RuntimeError as exc:
            log.warning("画面操作（%s）を完了できませんでした: %s", operation, exc)
            return JSONResponse({"message": str(exc)}, status_code=409)
        log.info("画面操作（%s）: %s", operation, message)
        return {"message": message}

    @app.post("/api/stand")
    def stand():
        return posture_response(track.stand, "立ち上がり")

    @app.post("/api/walk-mode/{mode}")
    def walk_mode(mode: Literal["classic", "standard"]):
        return posture_response(lambda: track.set_walk_mode(mode), f"歩行モードの変更（{mode}）")

    @app.post("/api/lie-down")
    def lie_down():
        return posture_response(track.lie_down, "伏せ")

    @app.post("/api/sit")
    def sit():
        return posture_response(lambda: track.sit(from_lying=True), "おすわり")

    if sim is not None:
        app.add_api_route("/api/sim/stand", stand, methods=["POST"])

        @app.post("/api/sim/uwb")
        def place_uwb(body: dict):
            try:
                return {"position": sim.place(body.get("x"), body.get("y"))}
            except (ValueError, TypeError) as exc:
                return JSONResponse({"message": str(exc)}, status_code=400)
            except RuntimeError as exc:
                return JSONResponse({"message": str(exc)}, status_code=503)

    if sim_human:
        @app.post("/api/sim/human")
        def move_human(body: dict):
            cmd = body.get("cmd")
            if cmd not in ("walk", "circle", "place", "stop"):
                return JSONResponse({"message": "人の操作がわかりません"}, status_code=400)
            try:
                return sim.human.move_human(cmd, x=body.get("x"), y=body.get("y"), speed=body.get("speed", WALK_SPEED))
            except (ValueError, TypeError) as exc:
                return JSONResponse({"message": str(exc)}, status_code=400)
            except RuntimeError as exc:
                return JSONResponse({"message": str(exc)}, status_code=503)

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
        log.info("停止操作: 停止のみを要求しました（/api/stop）")
        try:
            track.stop(confirm=True)
        except RuntimeError as exc:
            log.warning("停止操作: %s", exc)
            return JSONResponse({"message": str(exc)}, status_code=503)
        log.info("停止操作: Go2 の停止を確認しました（/api/stop）")
        return {"message": "Go2 の停止を確認しました"}

    @app.post("/api/rest")
    def rest():
        """画面の「止まる」：追尾を止め、止まったことを確かめてから伏せる。"""
        log.info("画面操作: 「止まる」を受け付けました。追尾を止めて伏せます")
        try:
            track.stop(confirm=True)
        except RuntimeError as exc:
            log.warning("画面操作「止まる」の停止確認に失敗しました: %s", exc)
            return JSONResponse({"message": str(exc)}, status_code=503)
        log.info("画面操作「止まる」: Go2 の停止を確認しました")
        try:
            message = track.lie_down()
        except RuntimeError as exc:
            log.warning("画面操作「止まる」の伏せを完了できませんでした: %s", exc)
            return JSONResponse({"message": f"止まりました。{exc}"}, status_code=409)
        log.info("画面操作「止まる」: %s", message)
        return {"message": message}

    @app.websocket("/ws/follow")
    async def follow(socket: WebSocket):
        stop_epoch = track.stop_epoch
        await socket.accept()
        owner = threading.Event()
        heartbeat = None
        message = STOPPED
        end_reason = "追尾終了の要求"

        async def receive_heartbeat():
            try:
                if await socket.receive_text() == "continue":
                    return True
            except WebSocketDisconnect:
                pass
            owner.set()
            return False

        try:
            command = await asyncio.wait_for(socket.receive_text(), HEARTBEAT_TIMEOUT)
            if command not in ("start", "start-manual"):
                return
            heartbeat = asyncio.create_task(receive_heartbeat())
            if command == "start-manual":
                await run_in_threadpool(track.start, owner, stop_epoch, manual=True)
            else:
                await run_in_threadpool(track.start, owner, stop_epoch)
            log.info("ブラウザーから追尾を開始しました")
            while (status := await run_in_threadpool(track.status, owner)) is not None:
                await socket.send_json({"message": status, "active": True})
                if not await asyncio.wait_for(heartbeat, HEARTBEAT_TIMEOUT):
                    break
                heartbeat = asyncio.create_task(receive_heartbeat())
        except asyncio.TimeoutError:
            message = "ブラウザとの通信が途切れました"
            end_reason = message
        except RuntimeError as exc:
            message = str(exc)
            end_reason = message
            log.warning("ブラウザーの追尾を続けられませんでした: %s", exc)
        except (WebSocketDisconnect, OSError):
            end_reason = "ブラウザーとの接続が閉じました"
            return
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            try:
                if await run_in_threadpool(track.stop, owner):
                    log.info("ブラウザーの追尾を停止しました: %s", end_reason)
            except RuntimeError as exc:
                message = str(exc)
                log.error("%s", message)
        try:
            if getattr(track, "fall_owner", None) is owner:
                if track.stop_unconfirmed:
                    message = STOP_UNCONFIRMED
                else:
                    message = FALL_PAUSED
                await socket.send_json({"message": message, "fall_paused": True})
            else:
                await socket.send_json({"message": message})
            await socket.close()
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass

    if fall is not None:
        add_fall_routes(app, fall)
    if watch is not None:
        add_watch_routes(app, watch, WatchMotion(track), camera=camera,
                         follow_status=lambda: follow_status(track, fall))
    return app


def voice_listener(env):
    """声の操作の VoiceListener を作る。FOLLOW_VOICE が 0・false・off・no（大文字小文字は問わない）なら
    None（声の操作を切る。Whisper は読まない）。モデルは WHISPER_MODEL（既定 small）、書き起こしの
    スレッドの数は WHISPER_THREADS（1 以上の整数、既定 2）。声は足すものなので、値の誤りで追尾の
    ページは止めない：ログに出して、FOLLOW_VOICE は入れたまま、WHISPER_THREADS は既定で動かす。
    av・faster-whisper・ctranslate2（voice_ltl.stt が使う）を読めない・Transcriber を作れないときも、
    ログに出して None（声なしで追尾のページを動かす。/api/config の voice は false）。"""
    switch = (env.get("FOLLOW_VOICE") or "").strip().lower()
    if switch in VOICE_OFF_VALUES:
        log.info("FOLLOW_VOICE=%s なので、声の操作を使いません", env.get("FOLLOW_VOICE"))
        return None
    if switch not in VOICE_ON_VALUES:
        log.warning("FOLLOW_VOICE は 1 か 0 にしてください（今: %r）。声の操作を使います", env.get("FOLLOW_VOICE"))
    raw = (env.get("WHISPER_THREADS") or "").strip()
    threads = int(raw) if raw.isdecimal() else 0
    if raw and threads < 1:
        log.warning("WHISPER_THREADS は 1 以上の整数にしてください（今: %r）。%d で動かします", raw, WHISPER_THREADS)
    if threads < 1:
        threads = WHISPER_THREADS
    try:
        # stt は faster-whisper（と、その中の ctranslate2）をモデルを読むとき（load）にだけ読むので、
        # ここで読めるかを確かめる。読めなければ、起動のあとでモデルの読み込みが失敗するのではなく、
        # 声なしで動かす。av は stt を読むときに読む
        import ctranslate2  # noqa: F401
        import faster_whisper  # noqa: F401

        from voice_ltl.stt import Transcriber  # 声を切ったときは読まない

        return VoiceListener(Transcriber((env.get("WHISPER_MODEL") or "").strip() or WHISPER_MODEL,
                                         cpu_threads=threads))
    except Exception:
        # 意図: 声は足すもの。av・faster-whisper・ctranslate2 が無い・壊れている、Transcriber を作れないなど、
        # どんな失敗でも追尾のページは止めない。ログに出して、声なし（None）で動かす。
        log.exception("声の操作を準備できません。声の操作を使わずに追尾のページを動かします")
        return None


WATCH_SAMPLES = Path(__file__).resolve().parents[1] / "watch_samples"   # 利用者の写真（git に入らない）


def follow_kind(env, simulating):
    """実機は robot。シミュレーションは SIM_KIND（fake・gazebo。空なら fake）。違えば ValueError。"""
    if not simulating:
        return "robot"
    raw = env.get("SIM_KIND") or ""
    kind = raw.strip().lower() or "fake"
    if kind not in ("fake", "gazebo"):
        raise ValueError(f"SIM_KIND は fake か gazebo にしてください（今: {raw!r}）")
    return kind


def follow_camera(kind, node, still=True):
    """偽の Go2 には画像が無いので、倒れの確かめが有効（still）なら、選べる絵を返すカメラにする。
    初めは「立っている人」（追尾を試すだけの人に、いきなり声かけが始まらないように）。"""
    if kind == "fake" and still:
        return StillCamera({**placeholder_images(), **load_still_images(WATCH_SAMPLES)}, "standing_person")
    return SimCamera(node) if kind in ("fake", "gazebo") else VideoHubCamera()


def follow_vision(kind, camera):
    if kind == "fake":
        return None
    model = Path(os.environ.get("FOLLOW_YOLO_MODEL") or Path(__file__).resolve().parents[1] / "out/yolov8n.onnx")
    if not model.is_file():
        log.info("人物検出のモデルがないため UWB だけで追尾します: %s", model)
        return None
    try:
        vision = FollowVision(camera, YoloPersonDetector(model))
    except Exception:
        log.exception("人物検出を起動できません。UWB の追尾を続けます")
        return None
    log.info("近距離の追尾で人物検出を使います: %s", model)
    return vision


def start_fall_check(kind, track, camera):
    """倒れの確かめを作って裏で動かす。(確かめ か None, 止める Event)。作れなければ追尾だけで動く。"""
    stop = threading.Event()
    try:
        fall = make_fall_check(os.environ, kind, track, camera)
    except Exception as exc:
        log.error("倒れの確かめは使えません（%s: %s）。追尾だけで動きます", type(exc).__name__, exc)
        return None, stop
    if fall is not None:
        threading.Thread(target=fall_loop, args=(fall, stop), name="go2-follow-fall", daemon=True).start()
        log.info("倒れの確かめ：AI は %s", fall.vision_label)
    return fall, stop


def start_watch(settings, kind, track, camera, stop):
    """家の中の見守りを作って裏で動かす。作れなければ None（追尾だけで動く）。
    設定の誤り（ValueError）は起動を止める（追尾のほかの設定と同じ）。"""
    motion = WatchMotion(track)
    try:
        watch = make_watch(settings, os.environ, kind, motion, WATCH_SAMPLES, camera=camera)
    except ValueError:
        raise
    except Exception as exc:   # 実機のカメラが作れない など
        log.error("見守りは使えません（%s: %s）。追尾だけで動きます", type(exc).__name__, exc)
        return None
    threading.Thread(target=watch_loop, args=(watch, stop), name="go2-watch", daemon=True).start()
    return watch


def link_fall_to_watch(fall, watch, clock=time.monotonic) -> None:
    """追従中の倒れの確かめ（FallCheck）の連絡を、見守り（Watch）の /watch のお知らせにする
    （設計書 docs/superpowers/specs/2026-12-16-follow-fall-to-watch-design.md）。
    連絡（モック）は見守りから 1 回だけ。どちらの画面で確認しても、両方が確認済みになる。
    呼び合いは、どちらも自分のロックの外から（追従 → 見守り の relay だけは追従のロックの中）。"""
    fall.relay = watch.report_follow_fall
    fall.on_ack = lambda: watch.acknowledge_follow(clock())
    watch.on_follow_ack = lambda: fall.acknowledge(fall.clock(), relay=False)
    fall.on_event = watch.record_follow_event      # 追尾が始まった・確かめた・声をかけた などを /watch の記録に


def follow_status(track, fall) -> dict:
    """/watch（追尾の見守りの画面）に出す、追尾と倒れの確かめの様子。
    following：追尾しているか、walking：人が歩いているか、waiting：人の横で止まり人の方を向いているか、
    fall：倒れの確かめ（None なら FALL_CHECK=0 で使わない）の state・返事を待つ残り秒・使えない理由・間隔。"""
    following = track.owner is not None
    person = getattr(track, "person", None)
    out = {"following": following,
           "walking": following and bool(getattr(person, "walking", False)),
           "waiting": following and bool(getattr(track, "waiting", False)),
           "fall": None}
    if fall is not None:
        snap = fall.snapshot(fall.clock())
        out["fall"] = {"state": snap["state"], "reply_left": snap["reply_left"], "refused": fall.refuse,
                       "settle_s": fall.config.settle_s, "recheck_s": fall.config.recheck_s}
    return out


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        host, port = listen_address(os.environ)
        page_port = ui_port(os.environ)
        wait_s = wait_ready_seconds(os.environ)
        simulating = sim_mode(os.environ)
        kind = follow_kind(os.environ, simulating)
        check_fall_settings(os.environ, kind)
        watch_settings = watch_config(os.environ)
        gazebo_human = kind == "gazebo"
        perception = perception_config()
        map_perception = perception_config(ignore_left_front_reflection=not simulating)
        store = FollowSettingsStore(follow_settings_path(os.environ, simulating, Path(__file__).resolve().parents[1]))
        walk, side, lidar_defaults = load_follow_defaults(store, side_config(os.environ), map_perception,
                                                         gazebo=gazebo_human)
        voice = voice_listener(os.environ)
        if voice is not None:
            # 最初の「止まって」が遅れないよう、裏でモデルを読み込んでおく（追尾は待たない）。
            threading.Thread(target=voice.warm_up, name="go2-follow-stt", daemon=True).start()
        link = RosLink(perception, obstacle_authority="pc" if simulating else "go2",
                       subscribe_lidar=False)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    stop_times = 0
    try:
        link.wait_ready(wait_s)
        link.prepare_onboard_avoidance()
        stop_times = 3
        with (closing(FollowPositions(simulate_uwb=simulating, perception=map_perception,
                                      lidar_defaults=lidar_defaults, gazebo_human=gazebo_human)) as positions,
              closing(SpinningLink(link)) as spinning):
            with (closing(follow_camera(kind, positions.node, still=fall_enabled(os.environ))) as camera,
                  ExitStack() as resources):
                vision = follow_vision(kind, camera)
                if vision is not None:
                    resources.enter_context(closing(vision))
                track = resources.enter_context(closing(WalkToUwb(spinning, positions, cfg=walk, side=side,
                                                                  gazebo_follow=gazebo_human, vision=vision)))
                sim = SimTools(positions.fake.tag, positions.fake if gazebo_human else None) if simulating else None
                fall, fall_stop = start_fall_check(kind, track, camera)
                watch = None
                try:
                    watch = start_watch(watch_settings, kind, track, camera, fall_stop)
                    if fall is not None and watch is not None:
                        link_fall_to_watch(fall, watch)
                        log.info("倒れの確かめの知らせは見守りの画面（/watch）に出します")
                    log.info("UWB 追尾のページ: http://localhost:%d", page_port)
                    if watch is not None:
                        log.info("見守り: http://localhost:%d/watch（AI: %s）", page_port, watch.vision_label)
                    uvicorn.run(create_follow_app(track, page_port, positions, sim, camera, voice, fall,
                                                  watch, settings_store=store, vision=vision),
                                host=host, port=port, timeout_graceful_shutdown=2)
                finally:
                    fall_stop.set()
                    if watch is not None:
                        watch.close()
                    if fall is not None:
                        fall.close()
    except (ValueError, RuntimeError) as exc:   # ValueError：見守りの AI の設定の誤り
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        pass
    finally:
        link.close(stop_times=stop_times)


if __name__ == "__main__":
    main()
