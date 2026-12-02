"""家族への連絡のモック。本物の送り先にはつながない。"""
import logging
import time

from voice_ltl import notify


def test_mock_notifier_logs_one_line_without_image(caplog, monkeypatch):
    monkeypatch.setattr(notify.time, "localtime",
                        lambda t: time.struct_time((2026, 12, 2, 12, 3, 45, 2, 336, 0)))
    n = notify.MockNotifier()
    a = notify.Alert(0.0, "台所の床に倒れています", 0.82, b"\xff\xd8IMAGEDATA", "image/jpeg")
    with caplog.at_level(logging.INFO, logger="voice_ltl.notify"):
        n.send(a)
    assert n.sent == [a]
    assert [r.getMessage() for r in caplog.records] == [
        "12:03:45 ここで家族にメールを送ります（モック）: 台所の床に倒れています（見込み 0.82）"]


def test_mock_notifier_keeps_every_alert_in_order():
    n = notify.MockNotifier()
    a = notify.Alert(1.0, "一", 0.7, b"a", "image/png")
    b = notify.Alert(2.0, "二", 0.9, b"b", "image/png")
    n.send(a)
    n.send(b)
    assert n.sent == [a, b]
