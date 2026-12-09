"""Go2 のスピーカーから声を出す（audiohub のメガホン方式。DDS の /api/audiohub/request）。

4001（開始）→ 4003（WAV の base64 を分けて送る）→ 再生の秒数 ＋ 1 秒待つ → 4002（終了）。
WAV は 16 kHz・モノラル・16 bit。公式の SDK には無い方法で、**実機で鳴るかはまだ確かめていない**
（DDS で鳴った記録：cerulion-inc/cerulion の Issue #52。送り方は go2_ros2_sdk の tts_node と
unitree_webrtc_connect の audiohub にならった）。班の PC では、まず python3 -m voice_ltl.say_check で試す。
"""
import base64
import io
import json
import logging
import threading
import time
import wave
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

AUDIOHUB_REQUEST_TOPIC = "/api/audiohub/request"
AUDIOHUB_RESPONSE_TOPIC = "/api/audiohub/response"
MEGAPHONE_START = 4001
MEGAPHONE_DATA = 4003
MEGAPHONE_STOP = 4002
BLOCK_CHARS = 16384
BLOCK_GAP_S = 0.15
START_GAP_S = 0.1
DISCOVERY_WAIT_S = 2.5     # 送る相手が見つかった直後の要求は取りこぼされることがある
SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"
SOUND_NAMES = ("are_you_ok", "notified")


def check_wav(wav: bytes) -> float:
    """16 kHz・モノラル・16 bit の WAV なら再生の秒数。違えば ValueError。"""
    try:
        with wave.open(io.BytesIO(wav), "rb") as w:
            rate, channels, width, frames = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"WAV ではありません（{exc}）") from None
    if (rate, channels, width) != (16000, 1, 2):
        raise ValueError(f"WAV は 16 kHz・モノラル・16 bit にしてください（今: {rate} Hz・{channels} ch・{8 * width} bit）")
    return frames / rate


def megaphone_requests(wav: bytes, block_chars: int = BLOCK_CHARS) -> list[tuple[int, str]]:
    """送る順の (api_id, parameter の JSON)。"""
    b64 = base64.b64encode(wav).decode()
    blocks = [b64[i:i + block_chars] for i in range(0, len(b64), block_chars)]
    data = [(MEGAPHONE_DATA, json.dumps({"current_block_index": n, "total_block_number": len(blocks),
                                         "block_content": block, "current_block_size": len(block)}))
            for n, block in enumerate(blocks, start=1)]
    return [(MEGAPHONE_START, "{}"), *data, (MEGAPHONE_STOP, "{}")]


def load_sounds(folder: Path = SOUNDS_DIR) -> dict[str, bytes]:
    sounds = {}
    for name in SOUND_NAMES:
        data = (folder / f"{name}.wav").read_bytes()
        check_wav(data)
        sounds[name] = data
    return sounds


class Go2Speaker:
    """say(name) は自分のスレッドで送り、すぐ戻る。送っている最中の say は捨てる（声を重ねない）。
    publish を渡さなければ rclpy のノードを作る（rclpy.init は済ませておく）。"""

    def __init__(self, sounds: dict[str, bytes], publish: Callable[[int, int, str], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self._sounds = dict(sounds)
        self._sleep = sleep
        self._interruptible = sleep is time.sleep   # 本番の待ちは、cancel ですぐ抜けられるようにする
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()          # 送るのは 1 つずつ
        self._cancel = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._pending: bytes | None = None          # 次に話す声（新しい say が古いものを置き換える）
        self._first = True
        self._next_id = time.monotonic_ns()
        self._waiting: dict[int, int] = {}       # 返事を待っている要求の id → api_id
        self.codes: list[tuple[int, int]] = []   # 返ってきた (api_id, code)
        self.last_error: str | None = None
        self._node = None
        self._publish = publish if publish is not None else self._ros_publisher()

    def _ros_publisher(self) -> Callable[[int, int, str], None]:
        import rclpy
        from rclpy.executors import SingleThreadedExecutor
        from unitree_api.msg import Request, Response

        self._node = rclpy.create_node("go2_fall_speaker")
        pub = self._node.create_publisher(Request, AUDIOHUB_REQUEST_TOPIC, 10)
        self._node.create_subscription(Response, AUDIOHUB_RESPONSE_TOPIC, self._on_response, 10)
        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self._node)
        self._halt = threading.Event()
        self._spin = threading.Thread(target=self._spin_loop, name="go2-fall-speaker", daemon=True)
        self._spin.start()

        def publish(request_id: int, api_id: int, parameter: str) -> None:
            msg = Request()
            msg.header.identity.id = request_id
            msg.header.identity.api_id = api_id
            msg.parameter = parameter
            pub.publish(msg)
        return publish

    def _spin_loop(self) -> None:
        while not self._halt.is_set():
            self._executor.spin_once(timeout_sec=0.1)

    def _on_response(self, msg) -> None:
        api_id = self._waiting.pop(msg.header.identity.id, None)
        if api_id is None:
            return
        code = msg.header.status.code
        self.codes.append((api_id, code))
        log.info("Go2 のスピーカーの返事：api %s、code %s", api_id, code)
        if code != 0:
            self.last_error = f"Go2 のスピーカーが断りました（api {api_id}、code {code}）"
            log.warning("%s", self.last_error)

    def estimate(self, name: str) -> float:
        """say(name) から言い終わるまでのおおよその秒数（返事を待つ時間を、言い終えてから数えるため）。"""
        wav = self._sounds.get(name)
        if wav is None:
            return 0.0
        blocks = len(megaphone_requests(wav)) - 2
        return ((DISCOVERY_WAIT_S if self._first else 0.0) + START_GAP_S + blocks * BLOCK_GAP_S
                + check_wav(wav) + 1.0)

    def say(self, name: str) -> None:
        """すぐ戻る。話している途中なら、それをやめて新しい声を話す。"""
        wav = self._sounds.get(name)
        if wav is None:
            self.last_error = f"声のファイルがありません：{name}"
            return
        with self._lock:
            self._pending = wav
            self._cancel.set()
            self._idle.clear()
        threading.Thread(target=self._next, name="go2-fall-say", daemon=True).start()

    def cancel(self) -> None:
        """話している途中の声をやめる（メガホンは閉じる）。"""
        with self._lock:
            self._pending = None
        self._cancel.set()

    def _next(self) -> None:
        with self._send_lock:
            with self._lock:
                wav, self._pending = self._pending, None
                if wav is None:                     # 取り消された、またはあとの say が先に話した
                    self._idle.set()
                    return
                self._cancel.clear()
                self.last_error = None
            self._send(wav)
            with self._lock:
                if self._pending is None:
                    self._idle.set()

    def _pause(self, seconds: float) -> None:
        if self._interruptible:
            self._cancel.wait(seconds)
        else:
            self._sleep(seconds)

    def _publish_one(self, api_id: int, parameter: str) -> None:
        self._next_id += 1
        self._waiting[self._next_id] = api_id
        self._publish(self._next_id, api_id, parameter)

    def _send(self, wav: bytes) -> None:
        opened = False
        try:
            seconds = check_wav(wav)
            if self._first:
                self._pause(DISCOVERY_WAIT_S)
                self._first = False
            self._waiting.clear()
            for api_id, parameter in megaphone_requests(wav):
                if self._cancel.is_set():
                    break
                if api_id == MEGAPHONE_STOP:
                    self._pause(seconds + 1.0)       # 鳴り終わってから止める（止めるのは finally）
                    break
                self._publish_one(api_id, parameter)
                if api_id == MEGAPHONE_START:
                    opened = True
                    self._pause(START_GAP_S)
                else:
                    self._pause(BLOCK_GAP_S)
        except Exception as exc:
            log.exception("Go2 のスピーカーに送れませんでした")
            self.last_error = f"Go2 のスピーカーに送れませんでした（{type(exc).__name__}）"
        finally:
            if opened:                              # 途中でやめても失敗しても、メガホンは閉じる
                try:
                    self._publish_one(MEGAPHONE_STOP, "{}")
                except Exception:
                    log.exception("Go2 のメガホンを閉じられませんでした")

    def wait(self, timeout: float) -> bool:
        return self._idle.wait(timeout)

    def close(self) -> None:
        if self._node is not None:
            self._halt.set()
            self._spin.join(timeout=2)
            self._executor.shutdown()
            self._node.destroy_node()
            self._node = None
