"""見守り：一人暮らしの高齢者が倒れていたら、家族に知らせる（設計書 docs/superpowers/specs/2026-12-02-fall-alert-design.md）。

その場で見回し（撮る → AI に聞く → 左に 90° 回る、を 4 枚分）、倒れていそうな写真があれば
しばらく待って撮り直し、まだ倒れていれば家族に連絡する（今はモック）。

追尾のページ（voice_ltl.follow）が /watch で出す。Go2 は追尾と分け合う（motion。follow.WatchMotion）：
- 旋回は motion.turn_left で頼む。追尾・立ち上がり・座る・伏せるの間は頼まず、見回しの途中で
  人の操作（追尾開始・「来て」など）が入ったら旋回をやめて、人の操作を先にする。
- 止める操作（画面の「止まる」・「止まって」）があったら、見守りも止まる。
- step() は 1 つのスレッド（watch_loop）からだけ呼ぶ。AI に聞いている数秒の間はロックを放し、
  画面の snapshot を待たせない。

motion が持つもの：
- stop_count()：止める操作の回数。増えたら見守りを止める
- status()：BUSY（追尾・姿勢を変えている・旋回中）か、"done"（最後の旋回を終えた）・"error"（終えられなかった）・"idle"
- generation()：Go2 を動かす操作（旋回・追尾開始・立つ・座る・伏せる）の通し番号。変わったら向きが変わったかもしれない
- turn_left(degrees, expect_gen)：expect_gen のままで空いていれば旋回を始め、新しい generation を返す。
  人の操作が先なら None、Go2 の様子で回れなければ RuntimeError
"""
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from voice_ltl.env_numbers import env_number, positive_seconds, ratio
from voice_ltl.notify import Alert, MockNotifier, Notifier
from voice_ltl.still_images import StillCamera, load_still_images, placeholder_images
from voice_ltl.vision import FakeVision, Judge, Verdict, VisionError, make_vision

log = logging.getLogger(__name__)

BUSY = ("busy",)        # motion.status() がこれなら、見回しも確かめも始めない
TURN_DEGREES = 90.0     # 見回しで 1 回に回る角度 [度]
CONFIRM_LABEL = "確かめ"
HISTORY_MAX = 1500      # 記録に残す出来事の数（1 分ごとの見回しで 1 日ほど）
SHOTS_KEPT = 96         # 記録から引ける写真の枚数（古いものから消す。連絡に使った写真は消さない）

# 記録（history）の出来事の種類
EV_START = "start"              # 見守りを始めた
EV_STOP = "stop"                # 見守りを止めた（画面・「止まる」・「止まって」）
EV_CLEAR = "clear"              # 一周見回して、倒れている人はいなかった
EV_SUSPECT = "suspect"          # 倒れているかもしれない写真があった（確かめに回る）
EV_NOT_FALLEN = "not_fallen"    # 確かめたら、倒れていなかった
EV_ALERT = "alert"              # 確かめても倒れていたので、家族に連絡した
EV_ACK = "ack"                  # 家族が連絡を見た（「様子を確認しました」）
EV_INTERRUPTED = "interrupted"  # 人の操作が先で、見回しをやめた
EV_ERROR = "error"              # カメラ・AI・旋回のつまずき
# 追従中の倒れの確かめ（follow_fall.FallCheck）から来る出来事（source="follow"）。種類は follow_fall の EV_*：
# follow_start・follow_end・clear・suspect・reply・not_fallen・walked・error（お知らせは report_follow_fall）

MSG_PERSON_FIRST = "人の操作（追尾・立つ・座るなど）を優先しました"
MSG_NO_FRAME = "カメラから写真が来ません"
MSG_TURN_FAILED = "旋回できませんでした"
MSG_TURN_TIMEOUT = "旋回が終わりません"
MSG_NOBODY_FALLEN = "見回しました：倒れている人は見つかりませんでした"
MSG_CONFIRM_NO = "確かめたところ、倒れていませんでした"
MSG_ALERTED = "転倒を確認し、メール通知のモックを記録しました"
MSG_ACK = "連絡を見て、様子を確認しました"
# 追従中の倒れ（follow_fall.FallCheck）を、見守りのお知らせとして受ける
# （設計書 docs/superpowers/specs/2026-12-16-follow-fall-to-watch-design.md）
SOURCE_FOLLOW = "follow"
FOLLOW_LABEL = "追従中"
MSG_FOLLOW_ALERTED = "追従中の転倒を確認し、メール通知のモックを記録しました"
MSG_ACK_ON_FOLLOW_PAGE = "追従のページで様子を確認しました"
MSG_STOPPED = "見守りを止めました"
MSG_MOVED_RESCAN = "確かめる前に Go2 が動いたので、見回しからやり直します"
MSG_FAKE_VISION_REFUSED = "Gazebo と実機では偽の AI は使えません（env.txt の WATCH_VISION=openrouter）"


@dataclass(frozen=True)
class WatchConfig:
    interval_s: float = 60.0       # 見回しの間隔（見回しが終わってから数える）
    confirm_s: float = 30.0        # 倒れていそうな写真から、確かめの撮り直しまで
    suspect: float = 0.4           # 見回しの 1 枚で確かめに回る、倒れている見込みの下限
    min_confidence: float = 0.6    # 確かめの 1 枚で連絡する、倒れている見込みの下限
    shots: int = 4                 # 一周の枚数
    settle_s: float = 0.5          # 旋回が終わってから、この秒数より後の写真だけ使う（ぶれ防止）
    frame_timeout_s: float = 3.0
    turn_timeout_s: float = 60.0


def watch_config(env: Mapping[str, str]) -> WatchConfig:
    """env.txt の WATCH_INTERVAL_S・WATCH_CONFIRM_S・WATCH_SUSPECT・WATCH_MIN_CONFIDENCE。空は既定。"""
    d = WatchConfig()
    return WatchConfig(
        interval_s=env_number(env, "WATCH_INTERVAL_S", d.interval_s, positive_seconds, " 0 より大きい秒数"),
        confirm_s=env_number(env, "WATCH_CONFIRM_S", d.confirm_s, positive_seconds, " 0 より大きい秒数"),
        suspect=env_number(env, "WATCH_SUSPECT", d.suspect, ratio, " 0〜1 の数"),
        min_confidence=env_number(env, "WATCH_MIN_CONFIDENCE", d.min_confidence, ratio, " 0〜1 の数"),
    )


@dataclass
class _Shot:
    id: int
    label: str
    at: float                 # time.time()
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
    """状態（snapshot の "state"）：off・waiting・scanning・confirming・alerted。
    scanning と confirming の中の段階（_phase）：capture → judging → turn → turning。"""

    def __init__(self, motion, camera, judge: Judge, notifier: Notifier, config: WatchConfig,
                 vision_label: str, refuse_start: str | None = None,
                 wall: Callable[[], float] = time.time, close_camera: bool = True):
        self.motion = motion
        self.camera = camera
        self.close_camera = close_camera   # 追尾のページとカメラを分け合うときは False（閉じるのは追尾）
        self.judge = judge
        self.notifier = notifier
        self.config = config
        self.vision_label = vision_label
        self.refuse_start = refuse_start
        self.wall = wall
        self._lock = threading.Lock()
        self._state = "off"
        self._phase: str | None = None
        self._message = ""
        self._stops_seen = motion.stop_count()
        # motion の generation：今の向きが決まったとき（見回しの始め・旋回の始め）のもの。
        # これが変わっていたら、人の操作が間に入った（旋回は断られ、確かめはやり直す）
        self._gen = 0
        self._next_scan = 0.0
        self._confirm_at = 0.0
        self._turn_started = 0.0
        self._oldest = 0.0             # 撮る段階で使える写真の、いちばん古い時刻
        self._deadline = 0.0           # 撮る段階の締め切り
        self._frame: tuple[str, bytes] | None = None   # AI に聞く写真（Content-Type, バイト列）
        self._index = 0                # 一周の何枚目か（0 から）
        self._shots: list[_Shot] = []  # 最後の見回しと確かめの写真
        self._kept: dict[int, _Shot] = {}   # 連絡に使った写真（画面から引けるように残す）
        self._store: OrderedDict[int, _Shot] = OrderedDict()   # 記録から引く写真（新しい SHOTS_KEPT 枚）
        self._alerts: list[dict] = []
        self._next_id = 1
        self._history: deque[dict] = deque(maxlen=HISTORY_MAX)
        self._history_rev = 0
        self._next_event = 1
        # 追従中の倒れのお知らせ：確認したら戻る状態（"off"・"waiting"。家の見回しのお知らせで
        # alerted に入ったときは None）と、確認待ちの追従のお知らせがあるか
        self._resume: str | None = None
        self._follow_pending = False
        # 追従のお知らせを /watch で確認したとき、ロックの外で呼ぶ（追従側も確認済みにする）
        self.on_follow_ack: Callable[[], None] | None = None

    # ---------------- 画面から ----------------
    def start(self, now: float) -> str | None:
        """始める（最初の見回しはすぐ）。始められなければ、その理由の文を返す。"""
        if self.refuse_start:
            return self.refuse_start
        with self._lock:
            if self._state == "off":
                self._stops_seen = self.motion.stop_count()   # 止まっている間の止めは数えない
                self._to_waiting(now, "", next_scan=now)
                self._record(EV_START, "見守りを始めました")
        return None

    def stop(self) -> None:
        with self._lock:
            self._to_off(MSG_STOPPED)
            self._resume = None
            self._follow_pending = False

    def scan_now(self, now: float) -> None:
        with self._lock:
            if self._state == "waiting":
                self._next_scan = now

    def acknowledge(self, now: float, relay: bool = True) -> None:
        """/watch の「様子を確認しました」。追従のお知らせがあれば、追従側にも伝える（relay=False なら伝えない）。"""
        with self._lock:
            if self._state != "alerted":
                return
            follow = self._follow_pending
            self._leave_alert(now, MSG_ACK)
        if follow and relay and self.on_follow_ack is not None:
            try:
                self.on_follow_ack()
            except Exception:
                log.exception("telling the follow check about the ack failed")

    def acknowledge_follow(self, now: float) -> None:
        """追従のページで確認した。追従のお知らせだけを確認済みにする（家の見回しのお知らせは残す）。"""
        with self._lock:
            if self._state != "alerted" or not self._follow_pending:
                return
            if self._resume is None:          # 家の見回しのお知らせも出ている
                self._follow_pending = False
                return
            self._leave_alert(now, MSG_ACK_ON_FOLLOW_PAGE)

    def report_follow_fall(self, alert: Alert, why: str, heard: str | None = None) -> None:
        """追従中の倒れの確かめが連絡すると決めた（why：no_reply・no_photo・help、heard：聞こえた言葉）。
        /watch を赤いお知らせにし、写真を残し、記録に足し、連絡（モック）を 1 回送る。
        追従側のロックの中から呼ばれるので、ここから追従側を呼ばない。"""
        with self._lock:
            verdict = Verdict(True, alert.likelihood, alert.description)
            shot = _Shot(self._next_id, FOLLOW_LABEL, alert.at, alert.content_type, alert.image, verdict, None)
            self._next_id += 1
            self._kept[shot.id] = shot
            self._alerts.append({"at": shot.at, "description": alert.description,
                                 "likelihood": alert.likelihood, "shot_id": shot.id,
                                 "source": SOURCE_FOLLOW, "why": why, "heard": heard})
            if self._state != "alerted":
                self._resume = "off" if self._state == "off" else "waiting"
            self._state = "alerted"
            self._phase = None
            self._message = MSG_FOLLOW_ALERTED
            self._follow_pending = True
            try:
                self.notifier.send(alert)
            except Exception as exc:
                log.exception("notify failed")
                self._message = f"家族への連絡に失敗しました（{type(exc).__name__}）"
            self._record(EV_ALERT, self._message, [shot], source=SOURCE_FOLLOW, why=why, heard=heard)

    def record_follow_event(self, kind: str, message: str, shot=None, **extra) -> None:
        """追従中の倒れの確かめの出来事を記録に足す（follow.link_fall_to_watch でつなぐ）。
        shot（follow_fall の _Shot）があれば写真を残し、記録から引けるようにする。
        追従側のロックの中から呼ばれるので、ここから追従側を呼ばない。"""
        with self._lock:
            shots = []
            if shot is not None:
                mine = _Shot(self._next_id, FOLLOW_LABEL, shot.at, shot.content_type, shot.image,
                             shot.verdict, shot.error)
                self._next_id += 1
                self._keep(mine)
                shots.append(mine)
            self._record(kind, message, shots, source=SOURCE_FOLLOW, **extra)

    def _leave_alert(self, now: float, message: str) -> None:
        """お知らせを確認した：入る前が止まっていた（その間に止める操作があった）なら off、ほかは waiting。"""
        if self._resume == "off":
            self._state = "off"
            self._phase = None
            self._message = ""
        else:
            self._to_waiting(now, "")
        self._resume = None
        self._follow_pending = False
        self._record(EV_ACK, message)

    def close(self) -> None:
        self.stop()
        if not self.close_camera:
            return
        try:
            self.camera.close()
        except Exception:
            log.exception("closing the watch camera failed")

    # ---------------- 進める ----------------
    def step(self, now: float) -> None:
        with self._lock:
            if self._motion_stopped():
                return
            self._advance(now)
            if self._phase != "judging":
                return
            kind, data = self._frame
        verdict, error = self._ask(data, kind)    # ロックの外（数秒かかることがある）
        with self._lock:
            # 返事を待つ間に止める操作があったら・画面で止められたら、答えは使わない
            if not self._motion_stopped() and self._phase == "judging":
                self._judged(now, kind, data, verdict, error)

    def _motion_stopped(self) -> bool:
        count = self.motion.stop_count()
        if count == self._stops_seen:
            return False
        self._stops_seen = count
        if self._state == "alerted" and self._follow_pending:
            self._resume = "off"       # 追従のお知らせは家族が確認するまで出す。確認のあとは止まったまま
        elif self._state != "off":
            self._to_off(MSG_STOPPED)
        return True

    def _advance(self, now: float) -> None:
        if self._phase == "capture":
            self._capture(now)
        elif self._phase == "turn":
            self._turn(now)
        elif self._phase == "turning":
            self._check_turn(now)
        elif self._state == "waiting":
            if now >= self._next_scan and self.motion.status() not in BUSY:
                self._state = "scanning"
                self._shots = []
                self._index = 0
                self._gen = self.motion.generation()
                self._begin_capture(now, settle=False)
        elif self._state == "confirming":
            if now < self._confirm_at or self.motion.status() in BUSY:
                return
            if self.motion.generation() != self._gen:
                self._to_waiting(now, MSG_MOVED_RESCAN, next_scan=now, event=EV_INTERRUPTED)
            else:
                self._begin_capture(now, settle=False)

    def _begin_capture(self, now: float, settle: bool) -> None:
        cfg = self.config
        self._phase = "capture"
        self._oldest = now + (cfg.settle_s if settle else 0.0)
        self._deadline = now + cfg.settle_s + cfg.frame_timeout_s
        self._capture(now)

    def _capture(self, now: float) -> None:
        try:
            frame = self.camera.latest()
        except Exception:
            log.exception("camera failed")
            frame = None
        if frame is not None and frame[0] >= self._oldest:
            self._frame = (frame[1], frame[2])
            self._phase = "judging"
        elif now > self._deadline:
            self._to_waiting(now, MSG_NO_FRAME, event=EV_ERROR)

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
        self._keep(shot)
        if verdict is None:
            self._to_waiting(now, error or MSG_NO_FRAME, event=EV_ERROR, shots=[shot])
        elif confirming:
            if verdict.fallen_likelihood >= self.config.min_confidence:
                self._alert(shot)
            else:
                self._to_waiting(now, MSG_CONFIRM_NO, event=EV_NOT_FALLEN, shots=[shot])
        elif verdict.fallen_likelihood >= self.config.suspect:
            self._state = "confirming"
            self._phase = None
            self._confirm_at = now + self.config.confirm_s
            self._message = f"倒れているかもしれません。{self.config.confirm_s:g} 秒後に確かめます"
            self._record(EV_SUSPECT, self._message, [shot])
        elif self._index + 1 >= self.config.shots:
            self._to_waiting(now, MSG_NOBODY_FALLEN, event=EV_CLEAR, shots=list(self._shots))
        else:
            self._phase = "turn"

    def _turn(self, now: float) -> None:
        try:
            gen = self.motion.turn_left(TURN_DEGREES, expect_gen=self._gen)
        except RuntimeError as exc:   # Go2 の様子で回れない（姿勢がわからない・状態が届かない など）
            self._to_waiting(now, f"{MSG_TURN_FAILED}（{exc}）", event=EV_ERROR)
            return
        if gen is None:
            self._to_waiting(now, MSG_PERSON_FIRST, event=EV_INTERRUPTED)
            return
        self._gen = gen
        self._turn_started = now
        self._phase = "turning"

    def _check_turn(self, now: float) -> None:
        if self.motion.generation() != self._gen:
            self._to_waiting(now, MSG_PERSON_FIRST, event=EV_INTERRUPTED)
            return
        status = self.motion.status()
        if status == "done":
            self._index += 1
            self._begin_capture(now, settle=True)
        elif status == "error":
            self._to_waiting(now, MSG_TURN_FAILED, event=EV_ERROR)
        elif now - self._turn_started > self.config.turn_timeout_s:
            self._to_waiting(now, MSG_TURN_TIMEOUT, event=EV_ERROR)

    def _alert(self, shot: _Shot) -> None:
        v = shot.verdict
        self._kept[shot.id] = shot
        self._alerts.append({"at": shot.at, "description": v.description,
                             "likelihood": v.fallen_likelihood, "shot_id": shot.id})
        self._state = "alerted"
        self._phase = None
        self._message = MSG_ALERTED
        try:
            self.notifier.send(Alert(shot.at, v.description, v.fallen_likelihood, shot.image,
                                     shot.content_type))
        except Exception as exc:
            log.exception("notify failed")
            self._message = f"家族への連絡に失敗しました（{type(exc).__name__}）"
        self._record(EV_ALERT, self._message, [shot])

    def _to_waiting(self, now: float, message: str, next_scan: float | None = None,
                    event: str | None = None, shots: list[_Shot] = ()) -> None:
        self._state = "waiting"
        self._phase = None
        self._message = message
        self._next_scan = now + self.config.interval_s if next_scan is None else next_scan
        if event is not None:
            self._record(event, message, shots)

    def _to_off(self, message: str) -> None:
        if self._state != "off":
            self._record(EV_STOP, message)
        self._state = "off"
        self._phase = None
        self._message = message

    def _keep(self, shot: _Shot) -> None:
        """記録から引けるように写真を残す。古いものから消す（連絡に使った写真は _kept に残る）。"""
        self._store[shot.id] = shot
        while len(self._store) > SHOTS_KEPT:
            self._store.popitem(last=False)

    def _record(self, kind: str, message: str, shots: list[_Shot] = (), **extra) -> None:
        """記録に出来事を足す（extra は追従のお知らせの source・why・heard など）。
        画面は snapshot の history_rev が変わったら /api/watch/history を引く。"""
        self._history.append({"id": self._next_event, "at": self.wall(), "kind": kind,
                              "message": message, "shots": [s.row() for s in shots], **extra})
        self._next_event += 1
        self._history_rev += 1

    # ---------------- 画面へ ----------------
    def snapshot(self, now: float) -> dict:
        with self._lock:
            camera = None
            if isinstance(self.camera, StillCamera):
                camera = {"names": self.camera.names(), "current": self.camera.current()}
            scanning = self._state == "scanning"
            return {
                "state": self._state,
                "next_scan_in": max(0.0, self._next_scan - now) if self._state == "waiting" else None,
                "confirm_in": (max(0.0, self._confirm_at - now)
                               if self._state == "confirming" and self._phase is None else None),
                # 見回しの進み具合：この一周で撮って AI に聞いた枚数と、一周の枚数
                "scan": {"taken": len(self._shots), "total": self.config.shots} if scanning else None,
                "message": self._message,
                "vision": self.vision_label,
                "shots": [s.row() for s in self._shots],
                "alerts": [dict(a) for a in self._alerts],
                "camera": camera,
                "history_rev": self._history_rev,
            }

    def history(self) -> dict:
        """記録（古い順）と、その版（snapshot の history_rev と同じ）。"""
        with self._lock:
            return {"rev": self._history_rev,
                    "events": [{**e, "shots": [dict(s) for s in e["shots"]]} for e in self._history]}

    def shot_image(self, shot_id: int) -> tuple[str, bytes] | None:
        with self._lock:
            shot = (next((s for s in self._shots if s.id == shot_id), None)
                    or self._store.get(shot_id) or self._kept.get(shot_id))
            return (shot.content_type, shot.image) if shot is not None else None

    def live_frame(self) -> tuple[float, str, bytes] | None:
        """カメラのいちばん新しい写真（time.monotonic() の時刻, Content-Type, バイト列）。無ければ None。
        見守りのロックは取らない（カメラは自分で守っている。step の撮影を待たせない）。"""
        try:
            return self.camera.latest()
        except Exception:
            log.exception("camera failed")
            return None


def make_watch(config: WatchConfig, env: Mapping[str, str], kind: str, motion, samples: Path,
               camera=None) -> Watch:
    """kind（fake・gazebo・robot）に合ったカメラ、WATCH_VISION の AI、連絡のモックで作る。
    偽の Go2 のカメラは、描いた絵と samples フォルダの写真を写す（初めは「倒れている人」）。
    Gazebo と実機は、追尾のページのカメラ（camera）を分け合う。設定がおかしければ ValueError。"""
    own = kind == "fake" or camera is None
    if kind == "fake":
        camera = StillCamera({**placeholder_images(), **load_still_images(samples)}, "fallen_person")
        name_of = camera.current
    else:
        if camera is None:
            raise ValueError("見守りには Go2 の前のカメラが要ります")
        name_of = lambda: ""   # noqa: E731
    try:
        judge, label = make_vision(env, name_of)
    except ValueError:
        if own:
            camera.close()
        raise
    # 偽の AI は写真の名前で答えるので、名前の無いカメラ（Gazebo・実機）では使えない
    refuse = MSG_FAKE_VISION_REFUSED if isinstance(judge, FakeVision) and kind != "fake" else None
    return Watch(motion, camera, judge, MockNotifier(), config, label, refuse, close_camera=own)


def watch_loop(watch: Watch, stop: threading.Event, period: float = 0.2) -> None:
    """stop が立つまで period ごとに watch.step。例外はログに出し、見守りを止めて続ける。"""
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


WATCH_WS_PERIOD = 0.5  # /ws/watch が snapshot を送る間隔 [s]


def still_camera_names(camera) -> dict | None:
    """偽のカメラ（StillCamera）なら、選べる絵の名前と今の絵。ほかのカメラは None。"""
    if isinstance(camera, StillCamera):
        return {"names": camera.names(), "current": camera.current()}
    return None


def watch_snapshot(watch: Watch, motion, camera=None, follow_status=None) -> dict:
    """/ws/watch が送るもの：Watch.snapshot() と、Go2 の空き具合（motion.status()）。
    camera（追尾のカメラ）を渡せば、偽のカメラの絵の選択はそのカメラのもの。
    follow_status を渡せば "follow" に追尾と倒れの確かめの様子（follow.follow_status）。"""
    snap = watch.snapshot(time.monotonic())
    snap["motion_status"] = motion.status()
    if camera is not None:
        snap["camera"] = still_camera_names(camera)
    snap["follow"] = follow_status() if follow_status is not None else None
    return snap


def add_watch_routes(app, watch: Watch, motion, camera=None, follow_status=None) -> None:
    """追尾のアプリに、見守りの画面と API を足す（アプリの LocalOnly をそのまま通る）。

    - GET /watch                見守りの画面（static/watch.html）
    - POST /api/watch/start     204。始められないときは 409 と理由（Gazebo・実機で偽の AI）
    - POST /api/watch/stop | now | ack   204（止める・今すぐ見回す・連絡を見た）
    - GET /api/watch/shot/N     見回し・確かめ・連絡の写真（新しい SHOTS_KEPT 枚と連絡の写真）。無ければ 404
    - GET /api/watch/history    {"rev": int, "events": [...]}：見守りの記録（古い順）
    - GET /api/watch/live       カメラのいまの写真。まだ無ければ 204。X-Frame-Age に写真の古さ [s]
    - POST /api/watch/camera    {"name": str}：偽のカメラの絵。偽のカメラでなければ 404、無い名前は 400
    - WS /ws/watch              watch_snapshot() を WATCH_WS_PERIOD ごとに

    camera（追尾のページのカメラ）を渡せば、いまの写真と偽のカメラの絵の選択はそのカメラを使う
    （/watch は追尾の見守りの画面なので、倒れの確かめと同じものを映す）。渡さなければ見守りのカメラ。
    """
    live_camera = camera if camera is not None else watch.camera

    def live_frame():
        if camera is None:
            return watch.live_frame()
        try:
            return camera.latest()
        except Exception:
            log.exception("camera failed")
            return None

    import asyncio

    from fastapi import HTTPException, Response, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, JSONResponse
    from pydantic import BaseModel
    from starlette.concurrency import run_in_threadpool

    from voice_ltl.web import STATIC

    class CameraIn(BaseModel):
        name: str

    @app.get("/watch")
    def watch_page():
        return FileResponse(STATIC / "watch.html", headers={"Cache-Control": "no-store"})

    @app.post("/api/watch/start", status_code=204)
    def watch_start():
        reason = watch.start(time.monotonic())
        if reason:
            raise HTTPException(409, reason)
        return Response(status_code=204)

    @app.post("/api/watch/stop", status_code=204)
    def watch_stop():
        watch.stop()
        return Response(status_code=204)

    @app.post("/api/watch/now", status_code=204)
    def watch_now():
        watch.scan_now(time.monotonic())
        return Response(status_code=204)

    @app.post("/api/watch/ack", status_code=204)
    def watch_ack():
        watch.acknowledge(time.monotonic())
        return Response(status_code=204)

    @app.get("/api/watch/shot/{shot_id}")
    def watch_shot(shot_id: int):
        found = watch.shot_image(shot_id)
        if found is None:
            raise HTTPException(404, "この写真はもうありません")
        kind, data = found
        return Response(data, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.get("/api/watch/history")
    def watch_history():
        return JSONResponse(watch.history(), headers={"Cache-Control": "no-store"})

    @app.get("/api/watch/live")
    def watch_live():
        frame = live_frame()
        if frame is None:
            return Response(status_code=204, headers={"Cache-Control": "no-store"})
        t, kind, data = frame
        age = max(0.0, time.monotonic() - t)
        return Response(data, media_type=kind,
                        headers={"Cache-Control": "no-store", "X-Frame-Age": f"{age:.1f}"})

    @app.post("/api/watch/camera", status_code=204)
    def watch_camera(req: CameraIn):
        select = getattr(live_camera, "select", None)
        if not callable(select):
            raise HTTPException(404, "偽のカメラではないので、画像は選べません")
        try:
            select(req.name)
        except KeyError:
            raise HTTPException(400, f"その画像はありません：{req.name}") from None
        return Response(status_code=204)

    @app.websocket("/ws/watch")
    async def watch_ws(websocket: WebSocket):
        await websocket.accept()  # LocalOnly が Host と Origin を確かめている
        try:
            while True:
                await websocket.send_json(await run_in_threadpool(watch_snapshot, watch, motion, camera,
                                                                  follow_status))
                await asyncio.sleep(WATCH_WS_PERIOD)
        except WebSocketDisconnect:
            pass
