"""Gazebo で人のモデルを動かし、確認できた位置を UWB シミュレータへ知らせる。"""

import json
import math
import time

from geometry_msgs.msg import PoseStamped
from ros_gz_interfaces.msg import Entity
from ros_gz_interfaces.srv import SetEntityPose, SpawnEntity
from std_msgs.msg import String

from sim.human import HUMAN_COMMAND_TOPIC, HUMAN_POSE_TOPIC, WALK_SPEED, circle_step, human_command, walk_step

NAME = "uwb_person"


def person_sdf():
    # レンダリング用の人型。Gazebo の LiDAR からも見える。追加ダウンロードは不要。
    shapes = (
        ("torso", "box", "<size>0.26 0.42 0.48</size>", "0 0 1.28 0 0 0", "0.06 0.38 0.65 1"),
        ("head", "sphere", "<radius>0.12</radius>", "0.02 0 1.67 0 0 0", "0.75 0.53 0.36 1"),
        ("left_leg", "box", "<size>0.16 0.15 0.86</size>", "0 0.11 0.46 0 0 0", "0.12 0.15 0.21 1"),
        ("right_leg", "box", "<size>0.16 0.15 0.86</size>", "0 -0.11 0.46 0 0 0", "0.12 0.15 0.21 1"),
        ("left_arm", "box", "<size>0.12 0.12 0.47</size>", "0 0.27 1.20 0 0 0", "0.06 0.38 0.65 1"),
        ("right_arm", "box", "<size>0.30 0.12 0.13</size>", "0.14 -0.25 1.20 0 0 0", "0.06 0.38 0.65 1"),
        ("remote", "box", "<size>0.10 0.06 0.04</size>", "0.30 -0.25 1.23 0 0 0", "0.95 0.57 0.06 1"),
    )
    visuals = "".join(f'<visual name="{name}"><pose>{pose}</pose><geometry><{shape}>{dimensions}</{shape}>'
                      f'</geometry><material><ambient>{color}</ambient><diffuse>{color}</diffuse></material></visual>'
                      for name, shape, dimensions, pose, color in shapes)
    return (f'<sdf version="1.9"><model name="{NAME}"><static>true</static><link name="body">{visuals}'
            '<collision name="body"><pose>0 0 0.80 0 0 0</pose><geometry><cylinder>'
            '<radius>0.21</radius><length>1.6</length></cylinder></geometry></collision></link></model></sdf>')


def fill_pose(msg, pose):
    msg.position.x, msg.position.y, yaw = pose
    msg.orientation.z = math.sin(yaw / 2)
    msg.orientation.w = math.cos(yaw / 2)


class GazeboHuman:
    def __init__(self, node, world, create):
        self.node = node
        self.create = create
        self.set_pose = node.create_client(SetEntityPose, f"/world/{world}/set_pose")
        self.publisher = node.create_publisher(PoseStamped, HUMAN_POSE_TOPIC, 10)
        node.create_subscription(String, HUMAN_COMMAND_TOPIC, self.on_command, 10)
        self.active = False
        self.pose = self.target = self.teleport = self.circle = None
        self.speed = WALK_SPEED
        self.pending = None
        self.request_at = -math.inf
        self.last_sim = None
        self.last_move_sim = None

    def on_command(self, msg):
        try:
            data = json.loads(msg.data)
            command = human_command(data.get("cmd"), data.get("x"), data.get("y"), data.get("speed", WALK_SPEED))
        except (AttributeError, ValueError, TypeError):
            return
        self.active = True
        cmd = command["cmd"]
        if cmd == "activate":
            return
        self.target = self.teleport = self.circle = None
        self.last_move_sim = None
        if cmd in ("walk", "circle"):
            point = (command["x"], command["y"])
            if cmd == "walk":
                self.target = point
            else:
                self.circle = point
            self.speed = command["speed"]
        elif cmd == "place":
            self.teleport = (command["x"], command["y"])

    def update(self, sim, robot):
        dt = 0 if self.last_sim is None else max(0, min(0.2, sim - self.last_sim))
        self.last_sim = sim
        if not self.active or robot is None or sim <= 0:
            return
        now = time.monotonic()
        if self.pending is not None and now - self.request_at > 2.0:
            pending, self.pending = self.pending, None
            pending.cancel()
        if self.pose is None:
            if self.pending is None and now - self.request_at >= 1.0 and self.create.service_is_ready():
                x, y, _, _, _, yaw = robot[:6]
                initial = (x + 2.0 * math.cos(yaw), y + 2.0 * math.sin(yaw), yaw)
                req = SpawnEntity.Request()
                req.entity_factory.name = NAME
                req.entity_factory.sdf = person_sdf()
                fill_pose(req.entity_factory.pose, initial)
                self.send(self.create, req, initial)
            return
        if dt <= 0:
            return  # Gazebo が一時停止していれば、古い位置で UWB 追尾を続けない。
        msg = PoseStamped()
        msg.header.frame_id = "world"
        msg.header.stamp = self.node.get_clock().now().to_msg()
        fill_pose(msg.pose, self.pose)
        self.publisher.publish(msg)
        if self.pending is not None or not self.set_pose.service_is_ready():
            return
        # set_pose の応答待ちで tick を飛ばしても、次の一歩に経過したシミュレーション時間を使う。
        if self.last_move_sim is not None and self.last_move_sim < sim:
            dt = min(0.2, sim - self.last_move_sim)
        self.last_move_sim = sim
        if self.teleport is not None:
            desired = (*self.teleport, self.pose[2])
            self.teleport = None
        elif self.circle is not None:
            desired = circle_step(self.pose, self.circle, self.speed, dt)
        elif self.target is not None:
            desired = walk_step(self.pose, self.target, self.speed, dt)
        else:
            return
        if desired != self.pose:
            req = SetEntityPose.Request()
            req.entity.name = NAME
            req.entity.type = Entity.MODEL
            fill_pose(req.pose, desired)
            self.send(self.set_pose, req, desired)

    def send(self, client, request, pose):
        self.request_at = time.monotonic()
        self.pending = client.call_async(request)

        def done(future):
            if future is not self.pending:
                return
            self.pending = None
            try:
                if future.result().success:
                    self.pose = pose
                    return
            except Exception as exc:
                self.node.get_logger().warning(f"人の位置を更新できません: {exc}")
                return
            self.node.get_logger().warning("Gazebo で人の位置を更新できませんでした")

        self.pending.add_done_callback(done)
