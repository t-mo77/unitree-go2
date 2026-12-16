"""追従中の倒れの確かめ（follow_fall）を見守り（watch）につなぐ（follow.link_fall_to_watch）。
連絡は見守りから 1 回だけ。どちらの画面で確認しても、両方が確認済みになる。"""
import threading

from tests.test_follow_fall import Rig as FallRig
from tests.test_watch import Rig as WatchRig
from voice_ltl.follow import link_fall_to_watch


def linked(script=(0.9, 0.7)):
    fall, watch = FallRig(script=list(script)), WatchRig()
    link_fall_to_watch(fall.check, watch.watch, clock=lambda: fall.t)
    return fall, watch


def to_alert(fall):
    fall.stop_here()
    fall.run(3.2)
    fall.run(15.5)


def test_follow_fall_shows_on_the_watch_and_mails_once():
    fall, watch = linked()
    to_alert(fall)
    assert fall.state() == "alerted" and watch.state() == "alerted"
    assert fall.notifier.sent == [] and len(watch.notifier.sent) == 1


def test_family_ack_clears_both():
    fall, watch = linked()
    to_alert(fall)
    watch.watch.acknowledge(watch.t)
    assert watch.state() == "off" and fall.state() == "watching"


def test_follow_page_ack_clears_both():
    fall, watch = linked()
    to_alert(fall)
    fall.check.acknowledge(fall.t)
    assert fall.state() == "watching" and watch.state() == "off"
    assert [e["kind"] for e in watch.watch.history()["events"]] == ["alert", "ack"]


def test_both_acks_at_once_do_not_lock_up():
    for _ in range(50):
        fall, watch = linked()
        to_alert(fall)
        a = threading.Thread(target=watch.watch.acknowledge, args=(watch.t,))
        b = threading.Thread(target=fall.check.acknowledge, args=(fall.t,))
        a.start()
        b.start()
        a.join(2)
        b.join(2)
        assert not a.is_alive() and not b.is_alive()
        assert watch.state() == "off" and fall.state() == "watching"
