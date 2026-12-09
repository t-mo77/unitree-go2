"""Go2 への音声を、コミュニティドライバーの WebRTC トラックで送る。"""

import asyncio
import ipaddress
import logging
import re
import threading
from contextlib import suppress

from voice_ltl.go2_speaker import SOUNDS_DIR, check_wav

log = logging.getLogger(__name__)

WARMUP_S = 9.0
CONNECT_TIMEOUT = 18.0
PLAYBACK_TAIL = 1.0
SOUND_PATHS = {"are_you_ok": SOUNDS_DIR / "are_you_ok_page.wav", "notified": SOUNDS_DIR / "notified.wav"}


class Go2WebRTCSpeaker:
    def __init__(self, env):
        self.ip = str(ipaddress.IPv4Address((env.get("FALL_GO2_IP") or "").strip() or "192.168.123.161"))
        self._key = (env.get("UNITREE_AES_128_KEY") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", self._key):
            raise ValueError("WebRTC 音声には UNITREE_AES_128_KEY（16 進数32桁）が必要です。")
        try:
            from unitree_webrtc_connect import QueuedAudioTrack
            from unitree_webrtc_connect.webrtc_driver import UnitreeWebRTCConnection, WebRTCConnectionMethod
        except (ImportError, OSError) as exc:
            raise ValueError("WebRTC 音声用の unitree_webrtc_connect と音声ライブラリを読み込めません。") from exc
        self._new_connection = lambda: UnitreeWebRTCConnection(
            WebRTCConnectionMethod.LocalSTA, ip=self.ip, aes_128_key=self._key)
        self._new_track = QueuedAudioTrack
        self._duration = {name: check_wav(path.read_bytes()) for name, path in SOUND_PATHS.items()}
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="go2-webrtc-audio", daemon=True)
        self._connection = self._track = self._prepare = self._playback = None
        self._ready = threading.Event()
        self._sent = threading.Event()
        self.last_error = None
        self._thread.start()
        self._loop.call_soon_threadsafe(self._ensure_connection)

    def estimate(self, name):
        startup = 0.0 if self._ready.is_set() else CONNECT_TIMEOUT + WARMUP_S
        return startup + self._duration[name] + PLAYBACK_TAIL

    def say(self, name):
        self._sent.clear()
        self._loop.call_soon_threadsafe(self._replace_playback, name)

    def wait(self, timeout):
        return self._sent.wait(timeout)

    def cancel(self):
        self._loop.call_soon_threadsafe(self._replace_playback, None)

    def _replace_playback(self, name):
        if self._playback is not None:
            self._playback.cancel()
        if self._ready.is_set() and self._track is not None:
            self._track.clear()
        self._playback = self._loop.create_task(self._play(name)) if name is not None else None

    def _ensure_connection(self):
        disconnected = self._connection is not None and not self._connection.isConnected
        if self._prepare is None or (self._prepare.done() and (not self._ready.is_set() or disconnected)):
            self._prepare = self._loop.create_task(self._connect())
        return self._prepare

    async def _connect(self):
        self._ready.clear()
        try:
            await self._disconnect()
            self._connection = self._new_connection()
            await asyncio.wait_for(self._connection.connect(), CONNECT_TIMEOUT)
            self._track = self._new_track(warmup=WARMUP_S)
            self._connection.pc.addTrack(self._track)
            # この無音フレームが送られた時点で、トラックの先頭にある待機用無音が終わる。
            await asyncio.wait_for(self._track.enqueue_pcm(bytes(3840)), WARMUP_S + 5)
            self._ready.set()
            self.last_error = None
        except Exception as exc:
            self.last_error = f"Go2 の WebRTC 音声に接続できませんでした（{type(exc).__name__}）。"
            log.warning("%s", self.last_error)
            await self._disconnect()

    async def _play(self, name):
        await asyncio.shield(self._ensure_connection())
        if not self._ready.is_set():
            self._sent.set()
            return
        track = self._track
        try:
            await asyncio.wait_for(track.play(str(SOUND_PATHS[name])), self._duration[name] + 5)
            await asyncio.sleep(PLAYBACK_TAIL)
            self.last_error = None
        except Exception as exc:
            track.clear()
            self._ready.clear()
            self.last_error = f"Go2 に WebRTC 音声を送れませんでした（{type(exc).__name__}）。"
            log.warning("%s", self.last_error)
        self._sent.set()

    async def _disconnect(self):
        connection, self._connection = self._connection, None
        self._track = None
        if connection is not None:
            with suppress(Exception):
                await asyncio.wait_for(connection.disconnect(), 3)

    async def _shutdown(self):
        for task in (self._playback, self._prepare):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await self._disconnect()

    def close(self):
        future = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
        try:
            future.result(timeout=5)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=1)
            if not self._thread.is_alive():
                self._loop.close()
