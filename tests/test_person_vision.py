import math

import pytest

from voice_ltl.person_vision import CAMERA_FORWARD_M, VisualTarget


def observation(target, stamp, robot_x, robot_yaw, person_x):
    # Project a fixed-height person into the image, including motion of the camera itself.
    dx = person_x - robot_x - CAMERA_FORWARD_M * math.cos(robot_yaw)
    dy = -CAMERA_FORWARD_M * math.sin(robot_yaw)
    depth = dx * math.cos(robot_yaw) + dy * math.sin(robot_yaw)
    offset = math.atan2(dy, dx) - robot_yaw
    cx = (1 - math.tan(offset) / target.tangent) / 2
    height = 0.45 / depth
    return target.update(stamp, [(cx - 0.04, 0.5 - height / 2, cx + 0.04, 0.5 + height / 2)],
                         (robot_x, 0, robot_yaw), person_x - robot_x, -robot_yaw)


def test_visual_target_distinguishes_camera_motion_from_person_motion():
    stationary = VisualTarget()
    moving = VisualTarget()
    for i in range(7):
        at = i * 0.2
        still = observation(stationary, at, 0.10 * at, 0.1 * at, 2.0)
        walking = observation(moving, at, 0.10 * at, 0.1 * at, 2.0 + 0.4 * at)
    assert still.velocity == (0.0, 0.0)
    assert walking.velocity == pytest.approx((0.4, 0.0))


def test_visual_target_ignores_ambiguous_people_and_requires_new_motion_history_after_a_gap():
    target = VisualTarget()
    assert target.update(0, [(0.4, 0.3, 0.54, 0.7), (0.46, 0.3, 0.6, 0.7)], (0, 0, 0), 2, 0) is None
    for i in range(7):
        match = observation(target, 0.2 * i, 0, 0, 2)
    assert match.velocity == (0.0, 0.0)
    match = observation(target, 2, 0, 0, 2)
    assert match.velocity is None
