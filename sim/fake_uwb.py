"""にせ UWB リモコン。実機と同じ /uwbstate（unitree_go/UwbState）を出す。

- リモコンの位置はオドメトリ座標（/sportmodestate の position と同じ座標）で持つ。
- /sportmodestate の Go2 の位置と向きから、距離 distance_est と相対方向 orientation_est
  （Go2 の正面が 0、左が正 [rad]）を求め、10 Hz で /uwbstate に出す。
- /sim/uwb（std_msgs/String、{"x": 2.0, "y": 0.5}）でリモコンを動かす。
  位置がまだ決まっていなければ、最初に届いた Go2 の位置の 2 m 前に置く。
- Gazebo の追尾では、/sim/human/pose で受けた人の位置をリモコンの位置にする。
- 実機の測位の揺れを真似て、距離と方向に雑音を足す。Gazebo では誤差が数サンプル続くようにする。

follow.py はシミュレーションのとき、このノードを同じプロセスの中で動かす。単独でも動く:
  python3 -m sim.fake_uwb
"""

import json
import math
import random
import threading
import time
from collections import deque
from typing import Optional, Tuple

import rclpy
from geometry_msgs.msg import PoseStamped
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from std_msgs.msg import String
from unitree_go.msg import SportModeState, UwbState

from sim.human import HUMAN_COMMAND_TOPIC, HUMAN_POSE_TOPIC, MAX_RANGE, human_command

UWB_TOPIC = "/uwbstate"
SIM_UWB_TOPIC = "/sim/uwb"
STATE_TOPIC = "/sportmodestate"
UWB_HZ = 10.0
START_AHEAD = 2.0   # 最初に置く位置：Go2 の前 [m]
HUMAN_FRESH_S = 0.7
GAZEBO_NOISE_DISTANCE = 0.10  # 距離誤差の標準偏差 [m]
GAZEBO_NOISE_BEARING = math.radians(10)  # 方位誤差の標準偏差 [rad]
GAZEBO_NOISE_CORRELATION = 0.9  # 10 Hz で約 1 秒かけて誤差が入れ替わる

Pose = Tuple[float, float, float]


class UwbTag:
    """リモコンの位置と、Go2 から見た距離・方向の計算（ROS に依存しない）。"""

    def __init__(self, noise_distance: float = 0.03, noise_bearing: float = math.radians(2.0),
                 rng: Optional[random.Random] = None, *, noise_correlation: float = 0.0):
        self.position: Optional[Tuple[float, float]] = None
        self.noise_distance = noise_distance
        self.noise_bearing = noise_bearing
        self.rng = rng or random.Random()
        self._lock = threading.Lock()
        if not 0.0 <= noise_correlation < 1.0:
            raise ValueError("noise_correlation must be in [0, 1)")
        self._correlation = noise_correlation
        self._innovation_scale = math.sqrt(1.0 - noise_correlation ** 2)
        self._errors = None

    def place(self, x: float, y: float) -> Tuple[float, float]:
        x, y = float(x), float(y)
        if not (math.isfinite(x) and math.isfinite(y)) or math.hypot(x, y) > MAX_RANGE:
            raise ValueError(f"リモコンの位置は原点から {MAX_RANGE:g} m 以内の数で指定してください")
        with self._lock:
            self.position = (x, y)
        return self.position

    def place_ahead(self, pose: Pose, distance: float = START_AHEAD) -> None:
        x, y, yaw = pose
        with self._lock:
            if self.position is None:
                self.position = (x + distance * math.cos(yaw), y + distance * math.sin(yaw))

    def measure(self, pose: Pose) -> Optional[Tuple[float, float]]:
        """Go2 の位置 pose から見た (距離 [m], 方向 [rad]、左が正)。位置が未定なら None。"""
        with self._lock:
            position = self.position
            if position is None:
                return None
            distance_error = self.rng.gauss(0.0, self.noise_distance)
            bearing_error = self.rng.gauss(0.0, self.noise_bearing)
            if self._errors is not None and self._correlation:
                prev_distance, prev_bearing = self._errors
                distance_error = self._correlation * prev_distance + self._innovation_scale * distance_error
                bearing_error = self._correlation * prev_bearing + self._innovation_scale * bearing_error
            self._errors = (distance_error, bearing_error)
        x, y, yaw = pose
        dx, dy = position[0] - x, position[1] - y
        distance = math.hypot(dx, dy) + distance_error
        bearing = math.atan2(dy, dx) - yaw + bearing_error
        return max(0.0, distance), math.atan2(math.sin(bearing), math.cos(bearing))


class FakeUwb(Node):
    def __init__(self, tag: Optional[UwbTag] = None, *, gazebo_human=False):
        super().__init__("fake_uwb")
        if tag is None:
            tag = (UwbTag(GAZEBO_NOISE_DISTANCE, GAZEBO_NOISE_BEARING, noise_correlation=GAZEBO_NOISE_CORRELATION)
                   if gazebo_human else UwbTag())
        self.tag = tag
        self.pose: Optional[Pose] = None
        self._human_pub = None
        self._human_time = None
        self._human_samples = deque(maxlen=5)
        self._human_speed = None
        self._activation_sent = -math.inf
        self._pub = self.create_publisher(UwbState, UWB_TOPIC, qos_profile_sensor_data)
        self.create_subscription(SportModeState, STATE_TOPIC, self._on_state, qos_profile_sensor_data)
        if gazebo_human:
            self._human_pub = self.create_publisher(String, HUMAN_COMMAND_TOPIC, 10)
            self.create_subscription(PoseStamped, HUMAN_POSE_TOPIC, self._on_human, 10)
        else:
            self.create_subscription(String, SIM_UWB_TOPIC, self._on_place, 10)
        self.create_timer(1.0 / UWB_HZ, self._on_timer)

    def _on_state(self, msg: SportModeState) -> None:
        pose = (float(msg.position[0]), float(msg.position[1]), float(msg.imu_state.rpy[2]))
        if all(map(math.isfinite, pose)):
            self.pose = pose
            if self._human_pub is None:
                self.tag.place_ahead(pose)

    def _on_human(self, msg):
        p = msg.pose.position
        try:
            x, y = self.tag.place(p.x, p.y)
        except ValueError:
            return
        stamp = msg.header.stamp.sec + msg.header.stamp.nanosec * 1e-9
        if self._human_samples and stamp < self._human_samples[-1][0]:
            self._human_samples.clear()
        self._human_samples.append((stamp, x, y))
        t0, x0, y0 = self._human_samples[0]
        self._human_speed = math.hypot(x - x0, y - y0) / (stamp - t0) if stamp > t0 else None
        self._human_time = time.monotonic()

    def _human_fresh(self, now):
        return self._human_time is not None and now - self._human_time <= HUMAN_FRESH_S

    def tag_position(self):
        if self._human_pub is not None and not self._human_fresh(time.monotonic()):
            return None
        return self.tag.position

    def human_speed(self):
        return self._human_speed if self._human_fresh(time.monotonic()) else None

    def move_human(self, cmd, **params):
        command = human_command(cmd, **params)
        if self._human_pub is None or not self._human_fresh(time.monotonic()):
            raise RuntimeError("Gazebo の人の位置がまだ届いていません")
        self._human_pub.publish(String(data=json.dumps(command)))
        return command

    def _on_place(self, msg: String) -> None:
        try:
            data = json.loads(msg.data)
            self.tag.place(data["x"], data["y"])
        except (ValueError, TypeError, KeyError) as exc:
            self.get_logger().warning(f"{SIM_UWB_TOPIC} の中身がわかりません: {msg.data!r}（{exc}）")

    def _on_timer(self) -> None:
        pose = self.pose
        if pose is None:
            return
        now = time.monotonic()
        if self._human_pub is not None and not self._human_fresh(now):
            if now - self._activation_sent >= 1.0:
                self._human_pub.publish(String(data=json.dumps(human_command("activate"))))
                self._activation_sent = now
            return
        measured = self.tag.measure(pose)
        if measured is None:
            return
        msg = UwbState()
        msg.distance_est, msg.orientation_est = float(measured[0]), float(measured[1])
        msg.channel = 0
        msg.error_state = 0
        msg.enabled_from_app = 1
        self._pub.publish(msg)


def main() -> None:
    rclpy.init()
    node = FakeUwb()
    node.get_logger().info(f"にせ UWB リモコンを起動しました（{SIM_UWB_TOPIC} で位置を変えられます）")
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
