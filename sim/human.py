"""Gazebo の UWB リモコンを持つ人の指示と、歩行の位置更新。"""

import math

HUMAN_COMMAND_TOPIC = "/sim/human/command"
HUMAN_POSE_TOPIC = "/sim/human/pose"
MAX_RANGE = 30.0
WALK_SPEED = 1.3
CIRCLE_RADIUS = 10.0


def human_command(cmd, x=None, y=None, speed=WALK_SPEED):
    if cmd in ("activate", "stop"):
        return {"cmd": cmd}
    if cmd not in ("place", "walk", "circle"):
        raise ValueError("人の操作がわかりません")
    try:
        x, y = float(x), float(y)
    except OverflowError as exc:
        raise ValueError("位置は有限値で指定してください") from exc
    limit = MAX_RANGE - CIRCLE_RADIUS if cmd == "circle" else MAX_RANGE
    if not math.hypot(x, y) <= limit:
        label = "円の中心" if cmd == "circle" else "位置"
        raise ValueError(f"{label}は原点から {limit:g} m 以内にしてください")
    result = {"cmd": cmd, "x": x, "y": y}
    if cmd != "place":
        try:
            speed = float(speed)
        except OverflowError as exc:
            raise ValueError("歩く速度は有限値で指定してください") from exc
        if not math.isfinite(speed) or speed < 0.1:
            raise ValueError("歩く速度は 0.1 m/s 以上の有限値で指定してください")
        result["speed"] = speed
    return result


def walk_step(pose, goal, speed, dt):
    x, y, yaw = pose
    gx, gy = goal
    dx, dy = gx - x, gy - y
    distance = math.hypot(dx, dy)
    if not distance or dt <= 0:
        return pose
    yaw = math.atan2(dy, dx)
    fraction = min(1.0, speed * dt / distance)
    return (gx, gy, yaw) if fraction == 1.0 else (x + dx * fraction, y + dy * fraction, yaw)


def circle_step(pose, center, speed, dt):
    """一番近い円周上の点まで歩き、そのまま反時計回りに周回する。"""
    x, y, yaw = pose
    cx, cy = center
    dx, dy = x - cx, y - cy
    distance = math.hypot(dx, dy)
    angle = math.atan2(dy, dx) if distance else yaw
    if not math.isclose(distance, CIRCLE_RADIUS, abs_tol=1e-9):
        entry = (cx + CIRCLE_RADIUS * math.cos(angle), cy + CIRCLE_RADIUS * math.sin(angle))
        return walk_step(pose, entry, speed, dt)
    if dt <= 0:
        return pose
    angle = math.remainder(angle + (speed / CIRCLE_RADIUS) * dt, math.tau)
    return cx + CIRCLE_RADIUS * math.cos(angle), cy + CIRCLE_RADIUS * math.sin(angle), angle + math.pi / 2
