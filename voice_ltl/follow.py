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
from collections import deque
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import rclpy
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response as HttpResponse
from fastapi.staticfiles import StaticFiles
from rclpy.executors import SingleThreadedExecutor
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import PointCloud2
from sensor_msgs_py import point_cloud2
from starlette.concurrency import run_in_threadpool
from unitree_go.msg import SportModeState, UwbState

from go2_nl_control.actions import (ACTIONS, CLASSIC, CLASSIC_WAIT_S, CLASSIC_WALK, LYING, MOVE, SITTING,
                                    STANDING, TO_CLASSIC)
from go2_nl_control.executor import STOP, Command, Executor
from go2_nl_control.supervisor import CLEAR, SENSOR_LOST, Step
from voice_ltl.camera import SimCamera, VideoHubCamera
from voice_ltl.avoid import free_length, obstacle_points
from voice_ltl.follow_fall import (add_fall_routes, check_fall_settings, fall_enabled, fall_loop, make_fall_check,
                                  reply_message)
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
STOP_FAILED = "Go2 に停止指令を送れません。純正リモコンで非常停止してください"
STOP_UNCONFIRMED = "Go2 の停止を確認できません。純正リモコンで非常停止してください"
STOP_CONFIRM_S = 0.3
MAX_TURN_WITHOUT_PROGRESS = math.radians(540)  # 進めないまま回ってよい角度（1.5 周）
TURN_PROGRESS_M = 0.15   # 目標までの距離がこれだけ縮んだら、回った量を数え直す [m]
MOVED_PROGRESS_M = 0.3   # Go2 がこれだけ動いても、回った量を数え直す [m]
UWB_FRESH_S = 0.5     # 自前の制御は、これより古い UWB の測定では動かない [s]
CLOUD_FRESH_S = 0.5   # これより古い点群は表示しない [s]
CLOUD_MAX_POINTS = 3000  # LiDAR 表示に送る点の数の上限
CONTROL_PERIOD = 0.1  # 自前の制御が Move を送る間隔 [s]（Move は 1 秒で切れる）
CLASSIC_CHECK_S = 0.5   # 追尾の間、Go2 が ClassicWalk（error_code 2010）かを見る間隔 [s]
CLASSIC_RESEND_S = 5.0  # ClassicWalk の送り直しは、この秒数に 1 回まで
CLASSIC_NOT_ENTERED = "ClassicWalk に入りませんでした（Go2 のソフトが V1.1.6 より前かもしれません）"
# Standing Lock の error_code：StandUp は終わり、BalanceStand はまだ（姿勢は UNKNOWN）。
# api_id の BALANCE_STAND（これも 1002）とは別のもの
STAND_LOCK = 1002
BUSY_WITH_OTHER = "追尾や立ち上がりが終わってから操作してください"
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
# 外してから STOP_PHRASES を見る（「まとめて止まって」は止める）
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


class FollowPositions:
    """追尾開始前にも見られる、位置表示専用の購読。"""

    fake = None   # シミュレーションのにせ UWB リモコン（sim.fake_uwb.FakeUwb）
    perception = None  # LiDAR の取り付け（None なら点群を受けない）
    cloud = None  # (受けた時刻, 機体座標の障害物の点 M×2)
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
        self.cloud = (now, obstacle_points(xyz, self.perception))

    def obstacles(self, max_age=CLOUD_FRESH_S):
        """新しい点群から求めた、機体座標の障害物の点（M×2）。届いていない・古ければ None。"""
        cloud = self.cloud
        if cloud is None or time.monotonic() - cloud[0] > max_age:
            return None
        return cloud[1]

    def obstacle_snapshot(self):
        """LiDAR 表示用の機体座標の点と距離。点群が無いか古ければ None。"""
        body = self.obstacles()
        if body is None:
            return None
        front_free = free_length(body, 0.0)
        step = max(1, -(-len(body) // CLOUD_MAX_POINTS))
        result = {"points": np.round(body[::step], 2).tolist(),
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
    # 人の位置・向きの推定。UWB の位置は人が止まっていても揺れるので、揺れに目標が振り回されないようにする。
    # 高齢者は歩くのが遅い（0.3 m/s を下回る人もいる）。遅い歩きも拾えるよう、長めの時間で動きを見る。
    median_s: float = 1.5         # 人の位置は、この間の測定の中央値 [s]
    velocity_s: float = 2.0       # 人の速さは、この間に中央値の位置が動いた量から求める [s]
    walk_speed: float = 0.15      # これより速く動いていれば歩いているとみなす [m/s]
    walk_confirm_s: float = 1.0   # 歩いている状態がこれだけ続いたら、その向きを人の向きにする [s]
    heading_rate: float = math.radians(45)  # 人の向きを変える速さの上限 [rad/s]（急に向きを変えない）
    hold_radius: float = 0.4      # 人が止まっている間、位置の揺れがこれより小さければ目標を動かさない [m]
    face_person_deadband: float = math.radians(15)  # 待つとき、人の方向とのずれがこれより小さければ向き直さない
    heading_tau: float = 1.5      # 人の向きのならしの時定数 [s]（測った向きへ少しずつ寄せる）
    reverse_angle: float = math.radians(120)  # 歩く向きがこれ以上変わったら、引き返したとみなす
    # Go2 の動き。高齢者のそばなので、穏やかに動く（後ろからついていく WalkConfig より控えめ）。
    max_speed: float = 0.6        # 横に並ぶとき・回り込むときの前進の上限 [m/s]（高齢者の歩く速さより少し速く）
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
        self.time = None

    def update(self, now, position):
        cfg = self.cfg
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

        if math.hypot(*self.velocity) >= cfg.walk_speed:
            self.moving_since = now if self.moving_since is None else self.moving_since
        else:
            self.moving_since = None
        self.walking = self.moving_since is not None and now - self.moving_since >= cfg.walk_confirm_s
        if self.walking:
            target = math.atan2(self.velocity[1], self.velocity[0])
            if self.heading is None:
                self.heading = target
            else:
                dt = now - self.time
                diff = math.atan2(math.sin(target - self.heading), math.cos(target - self.heading))
                # 引き返したときは一気に向きを変える（少しずつ回すと、並ぶ位置が人の前を回ってしまう）。
                change = diff if abs(diff) >= cfg.reverse_angle else _clamp(
                    diff * min(1.0, dt / cfg.heading_tau), cfg.heading_rate * dt)
                self.heading = math.atan2(math.sin(self.heading + change), math.cos(self.heading + change))
        if (self.walking or self.place is None
                or math.hypot(x - self.place[0], y - self.place[1]) > cfg.hold_radius):
            self.place = self.position
        self.time = now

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


def stand_steps(posture, code):
    """伏せ・おすわり・Standing Lock から立つ指令（最後に ClassicWalk）。姿勢がわからなければ RuntimeError。"""
    if code == STAND_LOCK:
        return ACTIONS["stand"].sequence[1:]
    if posture == SITTING:
        return ACTIONS["rise_sit"].sequence
    if posture != LYING:
        raise RuntimeError("リモコンで Go2 を伏せさせてから立たせてください")
    return ACTIONS["stand"].sequence


class WalkToUwb:
    """このプログラムが UWB の位置へ Go2 を歩かせる。"""

    def __init__(self, link, positions, cfg=WalkConfig(), side=SideConfig()):
        self.link = link
        self.positions = positions
        self.side_cfg = side
        self.person = PersonTracker(side)
        self.beside = False   # 人の横に並んで歩いているか（回り込んでいる間は False）
        self.facing_guess = None  # 人がまだ動いていないときに仮に使う人の向き
        self.waiting = False      # 人の横で止まり、人の方を向いているか
        self.beside_side = None   # いま並んでいる側（1: 人の左、-1: 右）。追尾を始めてから決める
        self.moved_from = None  # 回った量を数え始めたときの Go2 の位置
        self.cfg = cfg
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
            self._end_turn()
            check_robot(self.link)
            if self.positions.measurement() is None:
                raise RuntimeError("UWB リモコンの測位が届いていません")
            if owner.is_set():
                raise RuntimeError("ブラウザとの通信が途切れました")
            self.moves += 1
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
            self.beside = False
            self.facing_guess = None
            self.waiting = False
            self.beside_side = None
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
            if self.owner is not None or self.standing_up:
                raise RuntimeError(BUSY_WITH_OTHER)
            self._end_turn()
            check_robot_state(self.link)
            posture = self.link.posture()
            code = self.link.error_code()
            if posture == STANDING:
                if code == CLASSIC:
                    return "Go2 は立っています"
                steps, done = TO_CLASSIC, "Go2 を ClassicWalk にしました"   # 立っていても ClassicWalk に入れる
            else:
                steps, done = stand_steps(posture, code), "Go2 が立ちました"   # 最後に ClassicWalk
            self.halt.clear()
            self.moves += 1
            self.standing_up = True
        try:
            for api, delay in steps:
                check_robot_state(self.link)
                if not self._send_motion(Command(api)) or self.halt.wait(delay):
                    raise RuntimeError("立ち上がりの指令を中断しました")
            check_robot(self.link)
            return done if self.link.error_code() == CLASSIC else f"{done}。{CLASSIC_NOT_ENTERED}"
        finally:
            with self.lock:
                self.standing_up = False

    def sit(self):
        """追尾していない、立った Go2 を座らせる（おすわり）。"""
        with self.lock:
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            if self.owner is not None or self.standing_up:
                raise RuntimeError(BUSY_WITH_OTHER)
            self._end_turn()
            check_robot_state(self.link)
            posture = self.link.posture()
            if posture in (SITTING, LYING):
                return "Go2 は座っています" if posture == SITTING else "Go2 は伏せています"
            if posture != STANDING:
                raise RuntimeError("Go2 の姿勢がわからないため座らせません")
            self.halt.clear()
            self.moves += 1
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
            if self.owner is not None or self.standing_up or self.turning:
                return False
            if expect_moves is not None and self.moves != expect_moves:
                return False
            if self.stop_unconfirmed:
                raise RuntimeError(STOP_UNCONFIRMED)
            check_robot_state(self.link)
            posture = self.link.posture()
            stand = () if posture == STANDING else stand_steps(posture, self.link.error_code())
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
            self._enter_classic()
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
            target = (0.0, 0.0, 0.0)
            self.walking = False
            self.message = "UWB リモコンを見失いました。止まって待っています"
        else:
            distance, bearing = measured
            pose = self.link.pose()
            if self.side_cfg.side and pose is not None:
                target, progress = self._steer_beside(distance, bearing, pose)
            else:
                forward, turn = self._steer(distance, bearing)
                target, progress = (forward, 0.0, turn), distance
            self._count_turn(progress, pose, abs(target[2]) * dt)
        previous = self.velocity
        acc = self.side_cfg.acc if self.side_cfg.side else self.cfg.acc
        self.velocity = (_ramp_up(previous[0], target[0], acc * dt),
                         _ramp_up(previous[1], target[1], acc * dt),
                         _ramp_up(previous[2], target[2], self.cfg.turn_acc * dt))
        if any(self.velocity):
            self._send_motion(Command(MOVE, {"x": round(self.velocity[0], 3), "y": round(self.velocity[1], 3),
                                              "z": round(self.velocity[2], 3)}))
        elif any(previous):
            self._send_stop()
        self._keep_classic(dt)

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
        self.message = f"{goal}への追尾指令を送っています（残り {distance:.1f} m）"
        return forward, turn

    def _steer_beside(self, distance, bearing, pose):
        """人（リモコン）の横に並ぶ速度 (前進, 横, 旋回) と、横の位置までの距離（並んでいれば None）。

        人の位置と進む向きをオドメトリ座標で推定し、その横 offset [m] の位置を目標にする。
        遠ければ、その位置へ向きを変えてから歩く。
        近ければ、人の進む向きを向き、人の速さに合わせて前・横へ歩いてずれを詰める。
        人が止まって横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        """
        sc = self.side_cfg
        x, y, yaw = pose
        person = (x + distance * math.cos(yaw + bearing), y + distance * math.sin(yaw + bearing))
        self.person.update(time.monotonic(), person)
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
            approach = replace(self.cfg, stop_distance=sc.near / 2, resume_margin=0.0, max_speed=sc.max_speed,
                               max_turn=sc.max_turn)
            self.walking = True
            forward, turn = self._steer(gap, gap_bearing, approach, goal=f"人の{where}横")
            return self._keep_off_person((forward, 0.0, turn), distance, bearing), gap

        speed = self.person.speed_along(facing)
        wx = speed * math.cos(facing) + sc.gain * ex
        wy = speed * math.sin(facing) + sc.gain * ey
        forward = max(0.0, min(sc.max_speed, c * wx + s * wy))
        lateral = _clamp(-s * wx + c * wy, sc.max_lateral)
        turn_error = math.atan2(math.sin(facing - yaw), math.cos(facing - yaw))
        turn = 0.0 if abs(turn_error) < self.cfg.face_deadband else _clamp(
            self.cfg.turn_gain * turn_error, sc.max_turn)
        self.heading = facing
        self.walking = True
        # 人が止まり、横に着いたら、人の方を向いて待つ（前のカメラに人を映す）。
        # 人が歩き出すか、横の位置から離れたら、また人と同じ向きで並んで歩く。
        if self.waiting:
            self.waiting = not self.person.walking and gap < 2 * sc.hold
        else:
            self.waiting = not self.person.walking and gap < sc.hold
        if self.waiting:
            # 測った方向は揺れるので、ならした人の位置の方を向く。少しのずれでは向き直さない。
            to_person = math.atan2(py - y, px - x)
            off = math.atan2(math.sin(to_person - yaw), math.cos(to_person - yaw))
            self.heading = to_person
            turn = 0.0 if abs(off) < sc.face_person_deadband else _clamp(
                self.cfg.turn_gain * off, sc.max_turn)
            self.walking = turn != 0.0
            self.message = (f"人の{where}横で止まり、人の方を向いています。カメラの映像で確認してください"
                            if turn else
                            f"人の{where}横で、人の方を向いて待っています（リモコンまで {distance:.1f} m）")
            return (0.0, 0.0, turn), None
        self.message = f"人の{where}横を歩いています（リモコンまで {distance:.1f} m）"
        return self._keep_off_person((forward, lateral, turn), distance, bearing), None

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
        if t.owner is not None or t.standing_up or t.turning:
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


def create_follow_app(track, page_port, positions, sim=None, camera=None, transcribe=None, fall=None,
                      watch=None):
    """transcribe：声を文字にする VoiceListener（ただの関数なら VoiceListener に包む）。None なら声の操作なし。
    fall：倒れの確かめ（follow_fall.FallCheck）。あれば、その API と、返事を待つ間の声の扱いを足す。
    watch：家の中の見守り（watch.Watch）。あれば /watch の画面と API を足す。"""
    voice = transcribe if transcribe is None or isinstance(transcribe, VoiceListener) else VoiceListener(transcribe)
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
                "voice": voice is not None, "fall": fall is not None, "watch": watch is not None}

    @app.get("/api/camera")
    def camera_image():
        frame = camera.latest() if camera is not None else None
        if frame is None:
            return HttpResponse(status_code=204, headers={"Cache-Control": "no-store"})
        _, kind, data = frame
        return HttpResponse(content=data, media_type=kind, headers={"Cache-Control": "no-store"})

    if voice is not None:
        @app.get("/api/voice/state")
        def voice_state():
            """音声認識のモデルが使えるか（"loading"・"ready"・"failed"）。ページがマイクの欄に出す。"""
            return JSONResponse({"state": voice.state}, headers={"Cache-Control": "no-store"})

    def stop_by_voice():
        """声の「止まって」で止める。思わぬ例外も、停止を確かめられないこと（RuntimeError）にする。"""
        try:
            track.stop(confirm=True)
        except RuntimeError:
            raise
        except Exception as exc:
            # 意図: /api/voice を 500 にしない。止まったかは分からないので、純正リモコンで止めてもらう
            log.exception("「止まって」で止めるときに思わぬ異常が起きました")
            raise RuntimeError(STOP_UNCONFIRMED) from exc

    @app.post("/api/voice")
    async def hear_voice(request: Request, after_stop: bool = False):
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
            # 倒れた人の「待って、助けて」で追尾が止まり、見守りが消えないように（止めるのは画面のボタン）。
            verdict = await run_in_threadpool(fall.hear, text)
            return {"text": text, "intent": None, "message": reply_message(verdict)}
        intent = voice_intent(text)
        result = {"text": text, "intent": intent}
        try:
            if intent == VOICE_STOP:
                await run_in_threadpool(stop_by_voice)
                result["message"] = await run_in_threadpool(track.sit)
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

    if fall is not None:
        add_fall_routes(app, fall)
    if watch is not None:
        add_watch_routes(app, watch, WatchMotion(track))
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


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        host, port = listen_address(os.environ)
        page_port = ui_port(os.environ)
        wait_s = wait_ready_seconds(os.environ)
        simulating = sim_mode(os.environ)
        kind = follow_kind(os.environ, simulating)
        check_fall_settings(os.environ, kind)
        watch_settings = watch_config(os.environ)
        perception = perception_config()
        side = side_config(os.environ)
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
        map_perception = perception_config(ignore_left_front_reflection=not simulating)
        with (closing(FollowPositions(simulate_uwb=simulating, perception=map_perception)) as positions,
              closing(SpinningLink(link)) as spinning):
            with (closing(WalkToUwb(spinning, positions, side=side)) as track,
                  closing(follow_camera(kind, positions.node, still=fall_enabled(os.environ))) as camera):
                sim = SimTools(positions.fake.tag) if simulating else None
                fall, fall_stop = start_fall_check(kind, track, camera)
                watch = None
                try:
                    watch = start_watch(watch_settings, kind, track, camera, fall_stop)
                    log.info("UWB 追尾のページ: http://localhost:%d", page_port)
                    if watch is not None:
                        log.info("見守り: http://localhost:%d/watch（AI: %s）", page_port, watch.vision_label)
                    uvicorn.run(create_follow_app(track, page_port, positions, sim, camera, voice, fall,
                                                  watch),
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
