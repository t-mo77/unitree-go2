"""見守り：一人暮らしの高齢者が倒れていたら、家族に知らせる（設計書 docs/superpowers/specs/2026-12-02-fall-alert-design.md）。

決まった間隔で、その場で見回す（撮る → AI に聞く → 左に 90° 回る、を 4 枚分。旋回は 3 回）。
倒れている見込みが WATCH_SUSPECT 以上の写真があれば、その向きのまま WATCH_CONFIRM_S 秒待って撮り直し、
見込みが WATCH_MIN_CONFIDENCE 以上なら家族に連絡する（今はモック）。連絡は 1 回だけで、画面の
「確認した」で見守りに戻る。

- 旋回は Session.submit_formula（LLM を通さず、声の指示と同じ確認・監督器・実行器）で頼む。
  Session が忙しい（BUSY：声の指示が来ている・文字起こし中）ときは頼まない。見回しの途中で声の
  指示が入ったら、その見回しをやめる。「止まって」・停止ボタン（Session の stop）で見守りも止まる。
- 写真は、旋回が終わってから settle_s 秒より後に撮れたものだけを使う（ぶれた写真・古い写真を使わない）。
- AI やカメラが失敗したら、黙らずに message に出し、次の間隔でやり直す（連絡はしない）。

step(now) は 1 つのスレッド（watch_loop）からだけ呼ぶ。AI に聞いている間はロックを放す
（画面の snapshot が待たされないように）。その間に止められたら、答えは捨てる（_epoch）。
"""
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping

from voice_ltl.notify import Alert, Notifier
from voice_ltl.session import BUSY
from voice_ltl.vision import Judge, Verdict, VisionError

log = logging.getLogger(__name__)

TURN_FORMULA = "F turned_left"        # 左に 90° 回る（単語帳の「左旋回」1 回）
TURN_LABEL = "（見守り）左に回る"      # Session のログに出る指示の文

MSG_VOICE_FIRST = "声の指示を優先しました"
MSG_NO_FRAME = "カメラから写真が来ません"
MSG_TURN_FAILED = "旋回できませんでした"
MSG_TURN_TIMEOUT = "旋回が終わりません"
MSG_NOBODY_FALLEN = "見回しました：倒れている人は見つかりませんでした"
MSG_CONFIRM_NO = "確かめたところ、倒れていませんでした"
MSG_ALERTED = "家族に連絡しました（モック）"
MSG_STOPPED = "見守りを止めました"
MSG_MOVED_RESCAN = "確かめる前に声の指示で Go2 が動いたので、見回しからやり直します"
CONFIRM_LABEL = "確かめ"


@dataclass(frozen=True)
class WatchConfig:
    interval_s: float = 60.0       # 見回しの間隔（見回しが終わった時刻から数える）
    confirm_s: float = 30.0        # 怪しい写真から確かめの撮り直しまで
    suspect: float = 0.4           # 見回しの 1 枚で確かめに回る見込みの下限
    min_confidence: float = 0.6    # 確かめの 1 枚で連絡する見込みの下限
    shots: int = 4                 # 一周の枚数（旋回は shots - 1 回）
    settle_s: float = 0.5          # 旋回が終わってから、この秒数より後の写真だけ使う
    frame_timeout_s: float = 3.0   # 新しい写真をこれだけ待って来なければ失敗
    turn_timeout_s: float = 60.0   # 旋回がこれだけで終わらなければ失敗


def _env_number(env: Mapping[str, str], name: str, default: float, ok: Callable[[float], bool],
                rule: str) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not ok(value):
        raise ValueError(f"{name} は{rule}にしてください（今: {raw!r}）")
    return value


def watch_config(env: Mapping[str, str]) -> WatchConfig:
    """env.txt の WATCH_INTERVAL_S・WATCH_CONFIRM_S・WATCH_SUSPECT・WATCH_MIN_CONFIDENCE。空は既定。"""
    d = WatchConfig()
    seconds = lambda v: 0.0 < v < math.inf    # nan も外れる
    ratio = lambda v: 0.0 <= v <= 1.0
    return WatchConfig(
        interval_s=_env_number(env, "WATCH_INTERVAL_S", d.interval_s, seconds, " 0 より大きい秒数"),
        confirm_s=_env_number(env, "WATCH_CONFIRM_S", d.confirm_s, seconds, " 0 より大きい秒数"),
        suspect=_env_number(env, "WATCH_SUSPECT", d.suspect, ratio, " 0〜1 の数"),
        min_confidence=_env_number(env, "WATCH_MIN_CONFIDENCE", d.min_confidence, ratio, " 0〜1 の数"),
    )


@dataclass
class _Shot:
    id: int
    label: str
    at: float                 # wall の時刻
    content_type: str
    image: bytes
    verdict: Verdict | None
    error: str | None

    def row(self) -> dict:
        v = self.verdict
        return {"id": self.id, "label": self.label, "at": self.at,
                "person_visible": v.person_visible if v else None,
                "fallen_likelihood": v.fallen_likelihood if v else None,
                "description": v.description if v else None,
                "error": self.error}


class Watch:
    def __init__(self, session, camera, judge: Judge, notifier: Notifier, config: WatchConfig,
                 vision_label: str, refuse_start: str | None = None,
                 wall: Callable[[], float] = time.time):
        self.session, self.camera, self.judge, self.notifier = session, camera, judge, notifier
        self.config, self.vision_label, self.refuse_start, self.wall = config, vision_label, refuse_start, wall
        self._lock = threading.Lock()
        self._halt = threading.Event()   # Session が止まった（on_session_stop。ロックを取らない）
        self._epoch = 0                  # 止める・始めるたびに増やす。AI に聞いている間の変化を見分ける
        self._state = "off"
        self._phase: str | None = None   # scanning / confirming の中の段階：capture・judging・turn・turning
        self._message = ""
        self._next_scan = 0.0
        self._confirm_at = 0.0
        self._since = 0.0                # 撮る段階に入った時刻
        self._after_turn = False         # 撮る段階が旋回の直後か（settle_s を待つ）
        self._index = 0                  # 一周の何枚目か（0 から）
        self._gen: int | None = None     # 頼んだ旋回の generation
        # Session の generation：この見回しで Go2 の向きが決まったとき（見回しの始め・旋回の終わり）。
        # 旋回はこの generation のときだけ受け付けさせ（止め・声の指示が間に入ったら断られる）、
        # 確かめのときに変わっていたら、Go2 が動いたとみなして見回しからやり直す
        self._scan_gen: int | None = None
        self._confirm_gen: int | None = None
        self._turn_started = 0.0
        self._shots: list[_Shot] = []    # 最後の見回し（と確かめ）の写真
        self._kept: dict[int, _Shot] = {}   # 連絡に使った写真（画面から引けるように消さない）
        self._alerts: list[dict] = []
        self._next_id = 1

    # ---------------- 画面から ----------------
    def start(self, now: float) -> str | None:
        """見守りを始める（最初の見回しはすぐ）。始められなければ、その理由の文を返す。"""
        if self.refuse_start:
            return self.refuse_start
        with self._lock:
            if self._state != "off":     # 動いている見守りに届いた止めの合図は消さない
                return None
            self._halt.clear()           # 止まっている間に届いた古い合図だけ消す
            self._epoch += 1
            self._message = ""
            self._to_waiting(now, next_scan=now)
        return None

    def stop(self) -> None:
        with self._lock:
            self._to_off(MSG_STOPPED)

    def scan_now(self, now: float) -> None:
        with self._lock:
            if self._state == "waiting":
                self._next_scan = now

    def acknowledge(self, now: float) -> None:
        with self._lock:
            if self._state == "alerted":
                self._message = ""
                self._to_waiting(now)

    def on_session_stop(self) -> None:
        """Session の stop から呼ばれる（Session のロックの中）。ロックを取らずに合図だけ立てる。"""
        self._halt.set()

    # ---------------- 進める ----------------
    def step(self, now: float) -> None:
        with self._lock:
            if self._halt.is_set():
                self._halt.clear()
                if self._state != "off":
                    self._to_off(MSG_STOPPED)
                return
            job = self._advance(now)
        if job is None:
            return
        epoch, kind, data = job
        verdict, error = self._ask(data, kind)    # ロックの外（数秒かかることがある）
        with self._lock:
            if self._halt.is_set():               # 返事を待つ間に Session が止まった：答えは使わない
                self._halt.clear()
                self._to_off(MSG_STOPPED)
                return
            if epoch == self._epoch and self._phase == "judging":
                self._judged(now, kind, data, verdict, error)

    def _advance(self, now: float):
        """ロックの中で 1 段進める。AI に聞く写真があれば (epoch, Content-Type, バイト列) を返す。"""
        s, p = self._state, self._phase
        if s == "waiting":
            if now >= self._next_scan and self.session.status() not in BUSY:
                self._state = "scanning"
                self._shots = []
                self._index = 0
                self._scan_gen = self.session.generation()
                self._begin_capture(now, after_turn=False)
                return self._capture(now)
        elif s == "confirming" and p is None:
            if now >= self._confirm_at:
                if self.session.status() in BUSY:      # Go2 が動いている・声が来ている間は撮らない
                    return None
                if self.session.generation() != self._confirm_gen:
                    # 30 秒の間に声の指示で Go2 が動いた：別の向きの写真で確かめず、見回しからやり直す
                    self._message = MSG_MOVED_RESCAN
                    self._to_waiting(now, next_scan=now)
                    return None
                self._begin_capture(now, after_turn=False)
                return self._capture(now)
        elif p == "capture":
            return self._capture(now)
        elif p == "turn":
            self._turn(now)
        elif p == "turning":
            self._check_turn(now)
        return None

    def _begin_capture(self, now: float, after_turn: bool) -> None:
        self._phase = "capture"
        self._since = now
        self._after_turn = after_turn

    def _capture(self, now: float):
        cfg = self.config
        try:
            frame = self.camera.latest()
        except Exception:
            log.exception("camera failed")
            frame = None
        oldest = self._since + (cfg.settle_s if self._after_turn else 0.0)
        if frame is not None and frame[0] >= oldest:
            self._phase = "judging"
            return self._epoch, frame[1], frame[2]
        if now > self._since + cfg.settle_s + cfg.frame_timeout_s:
            self._fail(now, MSG_NO_FRAME)
        return None

    def _ask(self, data: bytes, kind: str) -> tuple[Verdict | None, str | None]:
        try:
            return self.judge(data, kind), None
        except VisionError as exc:
            return None, str(exc)
        except Exception as exc:   # 黙って「倒れていない」にしない
            log.exception("vision failed")
            return None, f"画像の判断でエラーが起きました（{type(exc).__name__}）"

    def _judged(self, now: float, kind: str, data: bytes, verdict: Verdict | None,
                error: str | None) -> None:
        confirming = self._state == "confirming"
        label = CONFIRM_LABEL if confirming else f"{self._index + 1}/{self.config.shots}"
        shot = _Shot(self._next_id, label, self.wall(), kind, data, verdict, error)
        self._next_id += 1
        self._shots.append(shot)
        if verdict is None:
            self._fail(now, error or MSG_NO_FRAME)
            return
        likelihood = verdict.fallen_likelihood
        if confirming:
            if likelihood >= self.config.min_confidence:
                self._alert(shot, verdict)
            else:
                self._message = MSG_CONFIRM_NO
                self._to_waiting(now)
        elif likelihood >= self.config.suspect:
            self._state = "confirming"
            self._phase = None
            self._confirm_gen = self._scan_gen     # この写真を撮った向きのときの generation
            self._confirm_at = now + self.config.confirm_s
            self._message = f"倒れているかもしれません。{self.config.confirm_s:g} 秒後に確かめます"
        elif self._index + 1 >= self.config.shots:
            self._message = MSG_NOBODY_FALLEN
            self._to_waiting(now)
        else:
            self._phase = "turn"

    def _turn(self, now: float) -> None:
        gen = None
        if self.session.status() not in BUSY:
            gen = self.session.submit_formula(TURN_FORMULA, TURN_LABEL, expect_gen=self._scan_gen)
        if gen is None:
            self._message = MSG_VOICE_FIRST
            self._to_waiting(now)
            return
        self._gen = gen
        self._turn_started = now
        self._phase = "turning"

    def _check_turn(self, now: float) -> None:
        if self.session.generation() != self._gen:
            self._message = MSG_VOICE_FIRST
            self._to_waiting(now)
            return
        status = self.session.status()
        if status == "done":
            self._index += 1
            self._scan_gen = self._gen             # 向きが決まった：次の旋回・確かめはこの generation で
            self._begin_capture(now, after_turn=True)
        elif status == "error":
            self._fail(now, MSG_TURN_FAILED)
        elif now - self._turn_started > self.config.turn_timeout_s:
            self._fail(now, MSG_TURN_TIMEOUT)

    def _alert(self, shot: _Shot, verdict: Verdict) -> None:
        alert = Alert(shot.at, verdict.description, verdict.fallen_likelihood, shot.image,
                      shot.content_type)
        self._kept[shot.id] = shot
        self._alerts.append({"at": shot.at, "description": verdict.description,
                             "likelihood": verdict.fallen_likelihood, "shot_id": shot.id})
        self._state = "alerted"
        self._phase = None
        self._message = MSG_ALERTED
        try:
            self.notifier.send(alert)
        except Exception as exc:
            log.exception("notify failed")
            self._message = f"家族への連絡に失敗しました（{type(exc).__name__}）"

    def _fail(self, now: float, message: str) -> None:
        self._message = message
        self._to_waiting(now)

    def _to_waiting(self, now: float, next_scan: float | None = None) -> None:
        self._state = "waiting"
        self._phase = None
        self._gen = None
        self._next_scan = now + self.config.interval_s if next_scan is None else next_scan

    def _to_off(self, message: str) -> None:
        self._epoch += 1
        self._state = "off"
        self._phase = None
        self._gen = None
        self._message = message

    # ---------------- 画面へ ----------------
    def snapshot(self, now: float) -> dict:
        with self._lock:
            camera = None
            names = getattr(self.camera, "names", None)
            current = getattr(self.camera, "current", None)
            if callable(names) and callable(current):
                camera = {"names": names(), "current": current()}
            return {
                "state": self._state,
                "next_scan_in": max(0.0, self._next_scan - now) if self._state == "waiting" else None,
                "message": self._message,
                "vision": self.vision_label,
                "shots": [s.row() for s in self._shots],
                "alerts": [dict(a) for a in self._alerts],
                "camera": camera,
            }

    def shot_image(self, shot_id: int) -> tuple[str, bytes] | None:
        with self._lock:
            for shot in self._shots:
                if shot.id == shot_id:
                    return shot.content_type, shot.image
            shot = self._kept.get(shot_id)
            return (shot.content_type, shot.image) if shot is not None else None


def watch_loop(watch: Watch, stop: threading.Event, period: float = 0.2) -> None:
    """stop が立つまで、period ごとに watch.step。例外はログに出し、見守りを止めて続ける。"""
    while not stop.is_set():
        try:
            watch.step(time.monotonic())
        except Exception:
            log.exception("watch step failed")
            try:
                watch.stop()
            except Exception:
                log.exception("watch stop failed")
        stop.wait(period)
