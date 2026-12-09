"""Go2 のスピーカー（audiohub のメガホン方式）。本物の Go2 には送らない。"""
import base64
import io
import json
import wave

import pytest

from voice_ltl.go2_speaker import (DISCOVERY_WAIT_S, MEGAPHONE_DATA, MEGAPHONE_START, MEGAPHONE_STOP,
                                   SOUND_NAMES, Go2Speaker, check_wav, load_sounds, megaphone_requests)


def tone(seconds=0.5, rate=16000, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * int(seconds * rate) * channels * width)
    return out.getvalue()


def test_check_wav_accepts_16k_mono_16bit_and_rejects_others():
    assert check_wav(tone(0.5)) == pytest.approx(0.5)
    for bad in (tone(rate=44100), tone(channels=2), tone(width=1), b"not a wav"):
        with pytest.raises(ValueError):
            check_wav(bad)


def test_megaphone_requests_split_the_base64():
    wav = tone(0.3)
    b64 = base64.b64encode(wav).decode()
    reqs = megaphone_requests(wav, block_chars=1000)
    assert reqs[0] == (MEGAPHONE_START, "{}") and reqs[-1] == (MEGAPHONE_STOP, "{}")
    assert all(api == MEGAPHONE_DATA for api, _ in reqs[1:-1])
    blocks = [json.loads(p) for _, p in reqs[1:-1]]
    assert len(blocks) == -(-len(b64) // 1000)
    assert [b["current_block_index"] for b in blocks] == list(range(1, len(blocks) + 1))
    assert {b["total_block_number"] for b in blocks} == {len(blocks)}
    assert "".join(b["block_content"] for b in blocks) == b64
    assert all(b["current_block_size"] == len(b["block_content"]) for b in blocks)


def test_speaker_sends_in_order_and_waits_before_stop():
    sent, slept = [], []
    spk = Go2Speaker({"are_you_ok": tone(2.0)}, publish=lambda rid, api, p: sent.append((rid, api)),
                     sleep=slept.append)
    spk.say("are_you_ok")
    assert spk.wait(5)
    apis = [api for _, api in sent]
    assert apis[0] == MEGAPHONE_START and apis[-1] == MEGAPHONE_STOP
    assert set(apis[1:-1]) == {MEGAPHONE_DATA}
    assert len({rid for rid, _ in sent}) == len(sent)            # 要求の id は毎回ちがう
    assert slept[0] == DISCOVERY_WAIT_S
    assert any(s >= 3.0 for s in slept)                          # 2.0 秒 + 1 秒待ってから止める
    assert spk.last_error is None


def test_discovery_wait_only_once():
    slept = []
    spk = Go2Speaker({"are_you_ok": tone(0.2)}, publish=lambda *a: None, sleep=slept.append)
    spk.say("are_you_ok")
    spk.wait(5)
    spk.say("are_you_ok")
    spk.wait(5)
    assert slept.count(DISCOVERY_WAIT_S) == 1


def test_publish_error_is_reported():
    def publish(*args):
        raise RuntimeError("no dds")
    spk = Go2Speaker({"are_you_ok": tone(0.2)}, publish=publish, sleep=lambda s: None)
    spk.say("are_you_ok")
    assert spk.wait(5)
    assert "RuntimeError" in spk.last_error


def test_unknown_name_sends_nothing():
    sent = []
    spk = Go2Speaker({"are_you_ok": tone(0.2)}, publish=lambda *a: sent.append(a), sleep=lambda s: None)
    spk.say("hello")
    assert spk.wait(1) and sent == [] and "hello" in spk.last_error


def test_committed_sounds_are_valid():
    sounds = load_sounds()
    assert set(sounds) == set(SOUND_NAMES)
    assert all(0.5 < check_wav(w) < 8.0 for w in sounds.values())


def test_cancel_stops_sending_and_closes_the_megaphone():
    sent = []
    spk = None

    def publish(rid, api, p):
        sent.append(api)
        if api == MEGAPHONE_DATA:
            spk.cancel()                                   # 1 ブロック送ったところで止める
    spk = Go2Speaker({"are_you_ok": tone(2.0)}, publish=publish, sleep=lambda s: None)
    spk.say("are_you_ok")
    assert spk.wait(5)
    assert sent == [MEGAPHONE_START, MEGAPHONE_DATA, MEGAPHONE_STOP]


def test_publish_error_still_closes_the_megaphone():
    sent = []

    def publish(rid, api, p):
        sent.append(api)
        if api == MEGAPHONE_DATA:
            raise RuntimeError("no dds")
    spk = Go2Speaker({"are_you_ok": tone(0.2)}, publish=publish, sleep=lambda s: None)
    spk.say("are_you_ok")
    spk.wait(5)
    assert sent[-1] == MEGAPHONE_STOP and "RuntimeError" in spk.last_error


def test_new_say_replaces_the_one_being_spoken():
    import threading
    gate = threading.Event()
    sent = []

    def sleep(seconds):
        if seconds > 1.5:          # 鳴り終わりを待つところで止めておく
            gate.wait(3)
    spk = Go2Speaker({"are_you_ok": tone(2.0), "notified": tone(1.0)},
                     publish=lambda rid, api, p: sent.append(api), sleep=sleep)
    spk._first = False
    spk.say("are_you_ok")
    spk.say("notified")            # 言いかけをやめて、新しい声を出す
    gate.set()
    assert spk.wait(5)
    assert sent.count(MEGAPHONE_START) == 2 and sent[-1] == MEGAPHONE_STOP


def test_estimate_covers_waits_and_the_voice():
    spk = Go2Speaker({"are_you_ok": tone(2.0)}, publish=lambda *a: None, sleep=lambda s: None)
    assert spk.estimate("are_you_ok") >= 2.0 + 1.0
    assert spk.estimate("missing") == 0.0
