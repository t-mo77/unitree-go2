import sys
import threading
from types import SimpleNamespace

import pytest

from voice_ltl.go2_webrtc_speaker import Go2WebRTCSpeaker, SOUND_PATHS, WARMUP_S


def test_webrtc_requires_a_device_key():
    with pytest.raises(ValueError, match="UNITREE_AES_128_KEY"):
        Go2WebRTCSpeaker({})


def test_webrtc_reuses_the_warmed_connection_for_both_messages(monkeypatch):
    events = []
    ready_to_play = threading.Event()
    alerted = threading.Event()

    class Track:
        def __init__(self, *, warmup):
            events.append(("warmup", warmup))

        async def enqueue_pcm(self, pcm):
            assert pcm == bytes(3840)

        async def play(self, path):
            events.append(("play", path))
            (ready_to_play if path == str(SOUND_PATHS["are_you_ok"]) else alerted).set()

        def clear(self):
            pass

    class Connection:
        def __init__(self, method, *, ip, aes_128_key):
            assert method == "local" and ip == "192.168.123.161" and aes_128_key == "a" * 32
            self.pc = SimpleNamespace(addTrack=lambda track: events.append(("track", type(track))))
            self.isConnected = False

        async def connect(self):
            events.append("connect")
            self.isConnected = True

        async def disconnect(self):
            events.append("disconnect")
            self.isConnected = False

    monkeypatch.setitem(sys.modules, "unitree_webrtc_connect", SimpleNamespace(QueuedAudioTrack=Track))
    monkeypatch.setitem(sys.modules, "unitree_webrtc_connect.webrtc_driver", SimpleNamespace(
        UnitreeWebRTCConnection=Connection, WebRTCConnectionMethod=SimpleNamespace(LocalSTA="local")))
    speaker = Go2WebRTCSpeaker({"UNITREE_AES_128_KEY": "a" * 32})
    try:
        speaker.say("are_you_ok")
        assert ready_to_play.wait(2)
        speaker.say("notified")
        assert alerted.wait(2)
    finally:
        speaker.close()
    assert events == [
        "connect", ("warmup", WARMUP_S), ("track", Track),
        ("play", str(SOUND_PATHS["are_you_ok"])), ("play", str(SOUND_PATHS["notified"])), "disconnect",
    ]
