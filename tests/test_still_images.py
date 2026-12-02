"""決まった画像を返す偽のカメラ（見守り用）と、描いた絵。"""
import struct
from pathlib import Path

import pytest

from voice_ltl import still_images
from voice_ltl.still_images import (PLACEHOLDER_NAMES, StillCamera, image_content_type,
                                    load_still_images, placeholder_images)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_placeholder_images_are_three_different_320x240_pngs():
    imgs = placeholder_images()
    assert tuple(imgs) == PLACEHOLDER_NAMES
    for ctype, data in imgs.values():
        assert ctype == "image/png" and data[:8] == PNG_SIGNATURE
        assert struct.unpack(">II", data[16:24]) == (320, 240)   # IHDR の幅と高さ
    assert len({data for _, data in imgs.values()}) == 3


@pytest.mark.parametrize("name,expect", [
    ("a.png", "image/png"), ("a.PNG", "image/png"), ("a.jpg", "image/jpeg"),
    ("a.JPEG", "image/jpeg"), ("a.txt", None), ("a", None),
])
def test_image_content_type(name, expect):
    assert image_content_type(Path(name)) == expect


def test_load_still_images_reads_jpeg_and_png(tmp_path):
    (tmp_path / "fallen_kitchen.JPG").write_bytes(b"\xff\xd8jpeg")
    (tmp_path / "note.txt").write_text("x")
    assert load_still_images(tmp_path) == {"fallen_kitchen": ("image/jpeg", b"\xff\xd8jpeg")}
    assert load_still_images(tmp_path / "missing") == {}


def test_still_camera_select_and_latest(monkeypatch):
    cam = StillCamera({"a": ("image/png", b"A"), "b": ("image/jpeg", b"B")}, "a")
    monkeypatch.setattr(still_images.time, "monotonic", lambda: 12.5)
    assert cam.latest() == (12.5, "image/png", b"A")
    assert cam.names() == ["a", "b"]
    cam.select("b")
    assert cam.current() == "b" and cam.latest()[1:] == ("image/jpeg", b"B")
    with pytest.raises(KeyError):
        cam.select("zzz")
    assert cam.current() == "b"


def test_still_camera_unknown_start_name():
    with pytest.raises(KeyError):
        StillCamera({"a": ("image/png", b"A")}, "b")
