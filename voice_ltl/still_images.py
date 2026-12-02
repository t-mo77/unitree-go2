"""決まった画像を返す偽のカメラ（見守りを偽の Go2 で試すため）と、PNG を作る関数。ROS 2 は使わない。

リポジトリは公開なので、人の写真は入れない：コードで描いた絵 3 枚と、利用者が git に入らない
watch_samples/ に置いた写真を使う。（sim_core.FakeCamera は見えた物の一覧を作るカメラで、別物。）
"""
import struct
import threading
import time
import zlib
from pathlib import Path

import numpy as np

PLACEHOLDER_NAMES = ("fallen_person", "standing_person", "empty_room")
_WIDTH, _HEIGHT = 320, 240
_FLOOR_Y = 150
_WALL = (205, 196, 180)
_FLOOR = (150, 120, 90)
_BODY = (60, 90, 160)
_SKIN = (235, 200, 170)
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def png_bytes(pixels: np.ndarray) -> bytes:
    """H×W×3（RGB）か H×W（グレー）の uint8 の配列を PNG にする（標準ライブラリだけ）。"""
    pixels = np.ascontiguousarray(pixels, dtype=np.uint8)
    height, width = pixels.shape[:2]
    color = 2 if pixels.ndim == 3 else 0
    rows = pixels.reshape(height, -1)
    raw = np.hstack([np.zeros((height, 1), dtype=np.uint8), rows]).tobytes()   # 各行に filter 0

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


def _room() -> np.ndarray:
    img = np.empty((_HEIGHT, _WIDTH, 3), dtype=np.uint8)
    img[:_FLOOR_Y] = _WALL
    img[_FLOOR_Y:] = _FLOOR
    return img


def _disc(img: np.ndarray, cx: int, cy: int, r: int, color) -> None:
    yy, xx = np.ogrid[:img.shape[0], :img.shape[1]]
    img[(xx - cx) ** 2 + (yy - cy) ** 2 <= r * r] = color


def placeholder_images() -> dict[str, tuple[str, bytes]]:
    """名前 → ("image/png", PNG)。床に倒れている人・立っている人・誰もいない部屋（320×240）。"""
    fallen = _room()
    fallen[185:210, 110:230] = _BODY      # 床の上に横たわった胴
    _disc(fallen, 95, 197, 15, _SKIN)
    standing = _room()
    standing[95:200, 145:175] = _BODY
    _disc(standing, 160, 80, 15, _SKIN)
    empty = _room()
    return {name: ("image/png", png_bytes(img))
            for name, img in zip(PLACEHOLDER_NAMES, (fallen, standing, empty))}


def image_content_type(path: Path) -> str | None:
    """拡張子（大文字も）から画像の Content-Type。png・jpg・jpeg 以外は None。"""
    return _IMAGE_TYPES.get(path.suffix.lower())


def load_still_images(folder: Path) -> dict[str, tuple[str, bytes]]:
    """folder の png・jpg・jpeg を、ファイル名の stem → (Content-Type, バイト列)。無ければ {}。"""
    if not folder.is_dir():
        return {}
    images = {}
    for path in sorted(folder.iterdir()):
        kind = image_content_type(path)
        if kind is not None and path.is_file():
            images[path.stem] = (kind, path.read_bytes())
    return images


class StillCamera:
    """選んだ 1 枚を、呼ばれるたびに今の時刻で返す（latest()・close() はほかのカメラと同じ形）。"""

    def __init__(self, images: dict[str, tuple[str, bytes]], current: str):
        if current not in images:
            raise KeyError(current)
        self._images = dict(images)
        self._current = current
        self._lock = threading.Lock()

    def names(self) -> list[str]:
        return list(self._images)

    def current(self) -> str:
        with self._lock:
            return self._current

    def select(self, name: str) -> None:
        if name not in self._images:
            raise KeyError(name)
        with self._lock:
            self._current = name

    def latest(self) -> tuple[float, str, bytes]:
        with self._lock:
            kind, data = self._images[self._current]
        return time.monotonic(), kind, data

    def close(self) -> None:
        pass
