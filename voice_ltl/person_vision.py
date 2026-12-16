"""前方カメラで UWB の追尾相手を探し、位置の変化をオドメトリ座標で見る。"""

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np


CAMERA_FOV = math.radians(120)
CAMERA_FORWARD_M = 0.32715  # go2_sensors.urdf.xacro の前方カメラ取り付け位置
VISION_ENTER_M = 3.0
VISION_EXIT_M = 4.0
FRAME_MAX_AGE = 0.55
log = logging.getLogger(__name__)


def angle_difference(a, b):
    return math.remainder(a - b, math.tau)


class YoloPersonDetector:
    """YOLOv8 COCO の raw ONNX 出力から、人物の矩形だけを返す。"""

    def __init__(self, model):
        import av
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        if self.session.get_inputs()[0].shape != [1, 3, 640, 640] or self.session.get_outputs()[0].shape != [1, 84, 8400]:
            raise ValueError("YOLOv8 COCO の 640×640・NMS なしの ONNX が必要です")
        self.decoders = {kind: av.CodecContext.create(codec, "r")
                         for kind, codec in (("image/png", "png"), ("image/jpeg", "mjpeg"))}
        self.packet = av.Packet

    def __call__(self, kind, data):
        decoder = self.decoders.get(kind)
        if decoder is None or not (frames := decoder.decode(self.packet(data))):
            return []
        image = frames[0]
        scale = 640 / max(image.width, image.height)
        width, height = round(image.width * scale), round(image.height * scale)
        pixels = image.reformat(width=width, height=height, format="rgb24").to_ndarray()
        left, top = (640 - width) // 2, (640 - height) // 2
        padded = np.full((640, 640, 3), 114, dtype=np.uint8)
        padded[top:top + height, left:left + width] = pixels
        tensor = np.ascontiguousarray(padded.transpose(2, 0, 1)[None], dtype=np.float32) / 255
        predictions = self.session.run(None, {self.input: tensor})[0][0].T
        # COCO の class 0 が person。他のクラスの方が確からしい候補は除く。
        people = predictions[(predictions[:, 4] >= 0.35) & (predictions[:, 4:].argmax(axis=1) == 0)]
        boxes = []
        for cx, cy, w, h, _ in sorted(people[:, :5], key=lambda row: -row[4]):
            x0, y0 = (cx - w / 2 - left) / width, (cy - h / 2 - top) / height
            x1, y1 = (cx + w / 2 - left) / width, (cy + h / 2 - top) / height
            # 左右に切れた枠は中心が信用できない。上下だけ切れた枠はカメラの向きにだけ使える。
            y0, y1 = max(0.0, y0), min(1.0, y1)
            if not (0.01 < x0 < x1 < 0.99 and y0 < y1):
                continue
            if any(_iou((x0, y0, x1, y1), other) > 0.45 for other in boxes):
                continue
            boxes.append(tuple(float(edge) for edge in (x0, y0, x1, y1)))
            if len(boxes) == 24:
                break
        return boxes


def _iou(a, b):
    w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h)


@dataclass(frozen=True)
class VisualObservation:
    direction: float  # オドメトリ座標でのカメラの視線方向
    velocity: tuple | None  # 未確定は None、停止の根拠があれば (0, 0)
    box_index: int


class VisualTarget:
    """UWB に合う人物を選び、矩形の中心・見かけの高さの変化を追う。"""

    def __init__(self, fov=CAMERA_FOV):
        self.tangent = math.tan(fov / 2)
        self.reset()

    def reset(self):
        self.samples = deque()
        self.scale = None

    def update(self, stamp, boxes, pose, distance, bearing):
        x, y, yaw = pose
        x += CAMERA_FORWARD_M * math.cos(yaw)
        y += CAMERA_FORWARD_M * math.sin(yaw)
        # UWB は機体中心からの測定。候補を比較するため、カメラ位置からの値に直す。
        relative_x = distance * math.cos(bearing) - CAMERA_FORWARD_M
        relative_y = distance * math.sin(bearing)
        distance, bearing = math.hypot(relative_x, relative_y), math.atan2(relative_y, relative_x)
        if self.samples and stamp - self.samples[-1][0] > FRAME_MAX_AGE:
            self.reset()
        previous = self.samples[-1] if self.samples else None
        expected = math.atan2(previous[2] - y, previous[1] - x) - yaw if previous else bearing
        candidates = []
        for index, (x0, y0, x1, y1) in enumerate(boxes):
            off = math.atan((1 - x0 - x1) * self.tangent)
            error = abs(angle_difference(off, expected))
            if error < math.radians(25 if previous is None else 18) and abs(angle_difference(off, bearing)) < math.radians(40):
                candidates.append((error, off, y1 - y0, y0 <= 0.01 or y1 >= 0.99, index))
        candidates.sort()
        if not candidates or (len(candidates) > 1 and candidates[1][0] - candidates[0][0] < math.radians(10)):
            return None
        _, off, height, clipped, index = candidates[0]
        direction = yaw + off
        if clipped:
            return VisualObservation(direction, None, index)
        depth = (self.scale / height) if previous else distance * math.cos(off)
        if abs(depth / math.cos(off) - distance) > max(0.75, distance * 0.35):
            return None
        person = (x + depth * math.cos(direction) / math.cos(off), y + depth * math.sin(direction) / math.cos(off))
        if previous and math.dist(previous[1:], person) > 0.28 + 1.8 * (stamp - previous[0]):
            return None
        if self.scale is None:
            self.scale = depth * height
        self.samples.append((stamp, *person))
        while stamp - self.samples[0][0] > 1.25:
            self.samples.popleft()
        velocity = None
        if len(self.samples) >= 5 and stamp - self.samples[0][0] >= 0.8:
            samples = np.asarray(self.samples)
            first = np.median(samples[:2], axis=0)
            last = np.median(samples[-2:], axis=0)
            move = last[1:] - first[1:]
            displacement = np.linalg.norm(move)
            spread = np.ptp(samples[:, 1:], axis=0)
            if displacement <= 0.08 and np.linalg.norm(spread) <= 0.18:
                velocity = (0.0, 0.0)
            elif displacement >= 0.18:
                velocity = tuple(move / (last[0] - first[0]))
        return VisualObservation(direction, velocity, index)


class FollowVision:
    """最新画像だけをバックグラウンドで処理し、追尾の制御周期を待たせない。"""

    def __init__(self, camera, detector, fov=CAMERA_FOV):
        self.camera, self.detector, self.fov = camera, detector, fov
        self._request = self._result = None
        self._session = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="go2-follow-vision", daemon=True)
        self._thread.start()

    def reset(self):
        self._request = self._session = None

    def observe(self, pose, distance, bearing, *, stopped=False):
        limit = VISION_EXIT_M if stopped or self._session is not None else VISION_ENTER_M
        if distance > limit:
            self.reset()
            return None
        if self._session is None:
            self._session = object()
        now = time.monotonic()
        self._request = (self._session, now, pose, distance, bearing)
        result = self._recent_result(now)
        return result[3] if result else None

    def _recent_result(self, now):
        result, request = self._result, self._request
        if (result and request and result[0] is request[0] is self._session
                and now - request[1] <= FRAME_MAX_AGE and now - result[1][0] <= FRAME_MAX_AGE):
            return result
        return None

    def camera_overlay(self):
        """検出に使った画像と枠を同時に返し、別のフレームへの描画を防ぐ。"""
        now = time.monotonic()
        result = self._recent_result(now)
        if result is None:
            request = self._request
            active = request is not None and now - request[1] <= FRAME_MAX_AGE
            return None, {"state": "pending" if active else "idle", "boxes": []}
        _, frame, boxes, observation = result
        state = "no_match"
        selected = None
        if observation is not None:
            selected = observation.box_index
            if observation.velocity is None:
                state = "checking"
            else:
                state = "moving" if any(observation.velocity) else "still"
        return frame, {"state": state, "boxes": boxes, "selected": selected}

    def _run(self):
        target = VisualTarget(self.fov)
        session = last_frame = None
        while not self._stop.wait(0.1):
            request = self._request
            if request is None or time.monotonic() - request[1] > FRAME_MAX_AGE:
                continue
            token, at, pose, distance, bearing = request
            if token is not session:
                target.reset()
                session, last_frame = token, None
            frame = self.camera.latest()
            if frame is None or frame[0] == last_frame or abs(frame[0] - at) > 0.25:
                continue
            stamp, kind, data = frame
            last_frame = stamp
            try:
                boxes = self.detector(kind, data)
                observation = target.update(stamp, boxes, pose, distance, bearing)
            except Exception:
                log.exception("人物検出を続けられません。UWB の追尾を続けます")
                return
            self._result = (session, frame, boxes, observation)

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
