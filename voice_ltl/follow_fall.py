"""追従の見守り：追従中に利用者が倒れたら、声をかけ、返事が無ければ家族に知らせる
（設計書 docs/superpowers/specs/2026-12-09-follow-fall-check-design.md）。

追従中は定期的に前のカメラで撮って AI に聞く。倒れていそうなら「大丈夫ですか？」と声を出し、
返事（書き起こした文）を AI に判断させる。
助けが要る・返事が無くまだ倒れていそうなら、家族に連絡する（モック）。
見守り（watch.py）につないだとき（follow.link_fall_to_watch）は、連絡を見守りに渡し、/watch の赤いお知らせにする
（設計書 docs/superpowers/specs/2026-12-16-follow-fall-to-watch-design.md）。

- 倒れの疑いで追従を停止し、同じ確認の声かけと返事待ちを続ける。
- 追従が終わったら（停止ボタン・「止まって」）、声かけの途中でも何も言わず、連絡もしない。
- step() は 1 つのスレッド（fall_loop）から呼ぶ。AI に聞いている間はロックを放し、答えが戻ったときに
  状況が変わっていれば（_round）、その答えは使わない。
- 声のページ（llm.py・session.py・server.py）には頼らない（PR #10 で消える予定のため）。
"""
import logging
import math
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Callable, Mapping

from voice_ltl.env_numbers import env_number, positive_seconds, ratio
from voice_ltl.go2_speaker import SOUNDS_DIR
from voice_ltl.notify import Alert, MockNotifier, Notifier
from voice_ltl.reply_judge import ReplyVerdict, judge_reply, make_reply_judge, normalize, urgent_help
from voice_ltl.still_images import StillCamera
from voice_ltl.vision import FakeVision, Judge, Verdict, VisionError, make_vision

log = logging.getLogger(__name__)

TEXTS = {"are_you_ok": "大丈夫ですか？ 聞こえたら、返事をしてください。",
         "notified": "ご家族に連絡しました。"}
PAGE_SOUNDS = {"are_you_ok": "are_you_ok_page.wav", "notified": "notified.wav"}

MSG_NO_FRAME = "カメラから写真が来ません"
# 見守りの記録（watch.Watch.record_follow_event）に渡す出来事の種類
EV_FOLLOW_START = "follow_start"   # 追尾が始まった（ここから見守る）
EV_FOLLOW_END = "follow_end"       # 追尾が終わった
EV_CLEAR = "clear"                 # 撮って確かめた：倒れている様子はない
EV_SUSPECT = "suspect"             # 倒れていそうなので、声をかけた
EV_REPLY = "reply"                 # 返事が聞こえた（reply="ok"・"unclear"。「助けて」などは alert になる）
EV_NOT_FALLEN = "not_fallen"       # 返事は無かったが、撮り直すと倒れていなかった
EV_ERROR = "error"                 # カメラ・AI のつまずき
MSG_ASKING = "倒れているかもしれません。声をかけて、返事を聞いています"
MSG_SILENT_NOT_FALLEN = "返事はありませんでしたが、倒れていないようです"
MSG_FAKE_VISION_REFUSED = "Gazebo と実機では偽の AI は使えません（env.txt の WATCH_VISION=openrouter）"
MSG_NO_GO2_SPEAKER = "Go2 のスピーカーが使えません。"
MSG_ECHO = "Go2 の声を拾ったようです（返事として扱いません）"
REASON_NO_REPLY = "返事がありません"
REASON_NO_PHOTO = "返事がありません（写真では確かめられませんでした）"
# 連絡のわけ（見守りの画面 /watch が、家族向けの文を選ぶのに使う）
WHY_NO_REPLY = "no_reply"
WHY_NO_PHOTO = "no_photo"
WHY_HELP = "help"
MSG_TOLD_WATCH = "見守りの画面に知らせました"
LATE_REPLY_S = 8.0     # 返事が無く「倒れていない」とした後も、この秒数は遅れて届いた返事を受ける
ASK_AGAIN_S = 60.0     # 「大丈夫」などで済んだあと、聞き直すまでの秒数

# Go2 やページが話した声を、追従のページのマイク（いつも聞いている）が拾うことがある。
# それを返事にすると、問いかけの「大丈夫」で連絡が消えるので、問いかけ・知らせの言い回しは取り除き、
# 残った部分だけを返事として判断する（「…返事をしてください。助けて」の「助けて」は残る）。
_OWN_TEXTS = sorted({normalize(t) for t in (
    "大丈夫ですか？ 聞こえたら、返事をしてください。", "聞こえたら、返事をしてください", "大丈夫ですか",
    "聞こえたら", "返事をしてください", "返事をして", "ご家族に連絡しました", "ご家族に連絡")},
    key=len, reverse=True)


def strip_own_voice(text: str) -> str:
    """問いかけ・知らせの言い回しを取り除いた残り（normalize した文）。空なら Go2 の声だけ。"""
    t = normalize(text)
    for own in _OWN_TEXTS:
        t = t.replace(own, "")
    return t


@dataclass(frozen=True)
class FallConfig:
    settle_s: float = 2.0          # 追従を始めてから最初に撮るまで
    recheck_s: float = 2.0         # 追従中に撮り直す間隔
    suspect: float = 0.4           # 声をかける、倒れている見込みの下限
    min_confidence: float = 0.6    # 返事が無いとき、撮り直して連絡する見込みの下限
    reply_s: float = 15.0          # 返事を待つ
    frame_timeout_s: float = 3.0


def fall_config(env: Mapping[str, str]) -> FallConfig:
    d = FallConfig()
    return FallConfig(
        settle_s=env_number(env, "FALL_SETTLE_S", d.settle_s, positive_seconds, " 0 より大きい秒数"),
        recheck_s=env_number(env, "FALL_RECHECK_S", d.recheck_s, positive_seconds, " 0 より大きい秒数"),
        suspect=env_number(env, "FALL_SUSPECT", d.suspect, ratio, " 0〜1 の数"),
        min_confidence=env_number(env, "FALL_MIN_CONFIDENCE", d.min_confidence, ratio, " 0〜1 の数"),
        reply_s=env_number(env, "FALL_REPLY_S", d.reply_s, positive_seconds, " 0 より大きい秒数"),
    )


def fall_voices(env: Mapping[str, str], kind: str) -> list[str]:
    """FALL_VOICE（go2・page をカンマで区切る）。空なら実機は go2,page、シミュレーションは page。"""
    raw = env.get("FALL_VOICE") or ""
    if not raw.strip():
        return ["go2", "page"] if kind == "robot" else ["page"]
    voices = [v.strip().lower() for v in raw.split(",") if v.strip()]
    if not voices or any(v not in ("go2", "page") for v in voices):
        raise ValueError(f"FALL_VOICE は go2・page をカンマで区切って書いてください（今: {raw!r}）")
    return voices


def go2_speaker_transport(env):
    transport = (env.get("FALL_GO2_TRANSPORT") or "").strip() or "dds"
    if transport not in ("dds", "webrtc"):
        raise ValueError("FALL_GO2_TRANSPORT は dds か webrtc にしてください。")
    return transport


class PageSpeaker:
    """ページで再生する音声を連番付きで配信する。"""

    SECONDS_PER_CHAR = 0.18    # 読み上げの速さのおおよそ

    def __init__(self):
        self._lock = threading.Lock()
        self._items: deque = deque(maxlen=10)
        self._next = 1
        self.instance = uuid.uuid4().hex[:8]   # 立ち上げ直しで連番が 1 に戻ったことを、ページが知るため

    def say(self, name: str) -> None:
        with self._lock:
            self._items.append({"id": self._next, "text": TEXTS[name], "name": name, "instance": self.instance})
            self._next += 1

    def estimate(self, name: str) -> float:
        return len(TEXTS[name]) * self.SECONDS_PER_CHAR

    def cancel(self) -> None:
        """ページは state が off になると読み上げをやめる（ここでは何もしない）。"""

    def recent(self) -> list[dict]:
        with self._lock:
            return list(self._items)


@dataclass
class _Shot:
    id: int
    at: float
    content_type: str
    image: bytes
    verdict: Verdict | None
    error: str | None

    def row(self) -> dict:
        v = self.verdict
        return {"id": self.id, "at": self.at,
                "person_visible": v.person_visible if v else None,
                "fallen_likelihood": v.fallen_likelihood if v else None,
                "description": v.description if v else None, "error": self.error}


class FallCheck:
    """状態（snapshot の "state"）：off・watching・capture（撮って聞く）・asking（声をかけて返事を待つ）・
    confirming（返事が無いので撮り直す）・alerted。"""

    def __init__(self, track, camera, judge: Judge, reply_judge: Callable[[str], ReplyVerdict],
                 speakers: list, notifier: Notifier, config: FallConfig, vision_label: str,
                 refuse: str | None = None, wall: Callable[[], float] = time.time,
                 clock: Callable[[], float] = time.monotonic):
        self.track = track
        self.camera = camera
        self.judge = judge
        self.reply_judge = reply_judge
        self.speakers = list(speakers)
        self.notifier = notifier
        self.config = config
        self.vision_label = vision_label
        self.refuse = refuse
        self.wall = wall
        self.clock = clock
        self.note = ""                   # 作るときに分かった注意（Go2 のスピーカーが使えない など）
        self._lock = threading.Lock()
        self._state = "off"
        self._session_owner = None
        self._message = refuse or ""
        self._round = 0                  # 撮る・声かけ・状態が変わるたびに増やす（古い答えを捨てる）
        self._judging = False
        self._following_since: float | None = None
        self._last_check: float | None = None
        self._oldest = 0.0
        self._deadline = 0.0
        self._reply_until = 0.0
        self._ask_id = 0                 # 声かけごとに増やす。その声かけへの返事かを見分ける
        self._late_until = 0.0           # 返事が無く済んだあとも、遅れた返事を受ける締め切り（clock）
        self._cleared_at: float | None = None   # 「大丈夫」と分かった時刻（聞き直しを控える）
        self._frame: tuple[str, bytes] | None = None
        self._heard: list[dict] = []
        self._shot: _Shot | None = None
        self._kept: dict[int, _Shot] = {}
        self._alerts: list[dict] = []
        self._next_id = 1
        self._speak_error = ""
        self._motion_error = ""
        # 見守り（watch.Watch）につないだとき（follow.link_fall_to_watch）：連絡は relay(Alert, why, heard) で
        # 見守りに渡し、ここの notifier では送らない。確認したら on_ack を呼ぶ（ロックの外）
        self.relay: Callable[[Alert, str, str | None], None] | None = None
        self.on_ack: Callable[[], None] | None = None
        # 見守りの記録に出来事を渡す（follow.link_fall_to_watch で watch.record_follow_event）。
        # on_event(種類, 文, 写真の _Shot か None, **extra)。relay と同じく、ここのロックの中から呼ぶ
        self.on_event: Callable[..., None] | None = None

    # ---------------- 外から ----------------
    def listening(self) -> bool:
        """返事として受ける間か（声かけ・撮り直しの間と、そのあと少しの間）。"""
        with self._lock:
            return not self.refuse and self._following() and self._accepting(self.clock())

    def _accepting(self, now: float) -> bool:
        return (self._state in ("asking", "confirming")
                or (self._state in ("watching", "capture") and now < self._late_until))

    def hear(self, text: str) -> ReplyVerdict | None:
        """返事を受ける間に聞こえた文。受けていなければ None。"""
        with self._lock:
            if self.refuse or not self._following() or not self._accepting(self.clock()):
                return None
            ask_id = self._ask_id
        if urgent_help(text):
            verdict = judge_reply(text, self.reply_judge)
        else:
            rest = strip_own_voice(text)
            if not rest:
                return ReplyVerdict("unclear", MSG_ECHO, "echo")
            verdict = judge_reply(rest, self.reply_judge)  # ロックの外（AI に聞くと 1〜2 秒）
        with self._lock:
            # 判断の間に時間切れ・撮り直しに進んでいても、同じ声かけへの返事なら当てる
            if self._ask_id != ask_id or not self._following() or self._state in ("off", "alerted"):
                return None
            self._heard.append({"text": text, "kind": verdict.kind, "reason": verdict.reason, "by": verdict.by})
            now = self.clock()
            if verdict.kind == "help":
                self._alert(f"「{text}」と言っています", WHY_HELP, text)
            elif verdict.kind == "ok" and self._state in ("asking", "confirming"):
                self._to_watching(now, f"「{text}」と返事がありました（{verdict.reason}）", checked=True)
                self._cleared_at = now
                self._emit(EV_REPLY, self._message, reply="ok", heard=text)
            elif verdict.kind == "ok":
                self._message = f"「{text}」と返事がありました（{verdict.reason}）"
                self._emit(EV_REPLY, self._message, reply="ok", heard=text)
            else:
                self._message = f"「{text}」は返事として分かりませんでした（{verdict.reason}）"
                self._emit(EV_REPLY, self._message, reply="unclear", heard=text)
        return verdict

    def acknowledge(self, now: float, relay: bool = True) -> None:
        """連絡を確認した。見守りにつないでいれば、見守りにも伝える（relay=False なら伝えない）。"""
        with self._lock:
            if self._state != "alerted":
                return
            self._to_watching(now, "", checked=True)
        if relay and self.on_ack is not None:
            try:
                self.on_ack()
            except Exception:
                log.exception("telling the watch about the ack failed")

    def stop(self) -> None:
        with self._lock:
            self._to_off()

    def close(self) -> None:
        self.stop()
        for speaker in self.speakers:
            close = getattr(speaker, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    log.exception("closing a speaker failed")

    # ---------------- 進める ----------------
    def step(self, now: float) -> None:
        with self._lock:
            if self.refuse:
                return
            owner = self._current_owner()
            if owner is not self._session_owner:
                if self._state != "off":
                    self._to_off()
                self._session_owner = owner
            if owner is None:
                return
            if self._state == "off":
                self._to_watching(now, "")
                self._emit(EV_FOLLOW_START, "追尾が始まりました")
            if self._state == "watching":
                if self.track.owner is not None:
                    self._watch(now)
            elif self._state == "asking":
                if now >= self._reply_until:
                    self._begin_shot(now, "confirming")
            elif self._state in ("capture", "confirming") and not self._judging:
                self._take_frame(now)
            if not self._judging or self._frame is None:
                return
            round_, (kind, data) = self._round, self._frame
            captured_at = self.wall()
            self._frame = None
        verdict, error = self._ask(data, kind)              # ロックの外（数秒かかることがある）
        with self._lock:
            self._judging = False
            if round_ != self._round:
                return
            if self._current_owner() is not owner:
                self._to_off()
                return
            after = self.clock()                            # AI に聞いた分だけ時間がたっている
            self._judged(after, captured_at, kind, data, verdict, error)

    def _following(self) -> bool:
        return self._session_owner is not None and self._current_owner() is self._session_owner

    def _current_owner(self):
        owner = self.track.owner
        return owner if owner is not None else getattr(self.track, "fall_owner", None)

    def _watch(self, now: float) -> None:
        cfg = self.config
        if self._following_since is None:
            self._following_since = now
        if now < self._following_since + cfg.settle_s:
            return
        if self._last_check is not None and now < self._last_check + cfg.recheck_s:
            return
        self._last_check = now
        self._begin_shot(now, "capture")

    def _begin_shot(self, now: float, state: str) -> None:
        self._state = state
        self._round += 1
        self._oldest = now
        self._deadline = now + self.config.frame_timeout_s
        self._take_frame(now)

    def _take_frame(self, now: float) -> None:
        try:
            frame = self.camera.latest()
        except Exception:
            log.exception("camera failed")
            frame = None
        if frame is not None and frame[0] >= self._oldest:
            self._frame = (frame[1], frame[2])
            self._judging = True
        elif now > self._deadline:
            if self._state == "confirming":      # 返事が無く、写真でも確かめられない：知らせる側に倒す
                self._alert(REASON_NO_PHOTO, WHY_NO_PHOTO)
            else:
                self._to_watching(now, MSG_NO_FRAME)
                self._emit(EV_ERROR, MSG_NO_FRAME)

    def _ask(self, data: bytes, kind: str) -> tuple[Verdict | None, str | None]:
        try:
            return self.judge(data, kind), None
        except VisionError as exc:
            return None, str(exc)
        except Exception as exc:   # 黙って「倒れていない」にしない
            log.exception("vision failed")
            return None, f"画像の判断でエラーが起きました（{type(exc).__name__}）"

    def _judged(self, now: float, captured_at: float, kind: str, data: bytes,
                verdict: Verdict | None, error: str | None) -> None:
        shot = _Shot(self._next_id, captured_at, kind, data, verdict, error)
        self._next_id += 1
        confirming = self._state == "confirming"
        if confirming and verdict is None:
            self._message = error or MSG_NO_FRAME
            self._alert(REASON_NO_PHOTO, WHY_NO_PHOTO)  # 返事が無く、写真でも確かめられない：知らせる側に倒す
        elif confirming and verdict.fallen_likelihood >= self.config.min_confidence:
            self._shot = shot
            self._alert(REASON_NO_REPLY, WHY_NO_REPLY)
        elif confirming:
            self._to_watching(now, MSG_SILENT_NOT_FALLEN, checked=True)
            self._cleared_at = now
            self._late_until = now + LATE_REPLY_S
            self._emit(EV_NOT_FALLEN, MSG_SILENT_NOT_FALLEN, shot)
        elif verdict is None:
            self._shot = shot
            self._to_watching(now, error or MSG_NO_FRAME)
            self._emit(EV_ERROR, self._message, shot)
        elif verdict.fallen_likelihood >= self._ask_bar(now):
            self._shot = shot
            if self._start_asking(now):
                self._emit(EV_SUSPECT, MSG_ASKING, shot)
        elif verdict.fallen_likelihood >= self.config.suspect:   # 少し前に済んだので、聞き直しを控えた
            self._shot = shot
            self._to_watching(now, f"少し前に「大丈夫」と分かったので、声はかけません（見込み "
                                   f"{verdict.fallen_likelihood:.2f}）")
            self._emit(EV_CLEAR, self._message, shot, held=True)
        else:
            self._shot = shot
            self._to_watching(now, f"倒れている様子はありません（見込み {verdict.fallen_likelihood:.2f}）")
            self._emit(EV_CLEAR, self._message, shot)

    def _ask_bar(self, now: float) -> float:
        """声をかける見込みの下限。一度済んでいれば、しばらく聞かず、そのあとは高めにする。"""
        if self._cleared_at is None:
            return self.config.suspect
        if now - self._cleared_at < ASK_AGAIN_S:
            return math.inf
        return self.config.min_confidence

    def _start_asking(self, now: float) -> bool:
        pause_motion = getattr(self.track, "pause_for_fall", None)
        if pause_motion is not None:
            try:
                if not pause_motion(self._session_owner):
                    self._to_off()
                    return False
                log.info("倒れの確かめ: Go2 の停止を確認しました")
            except RuntimeError as exc:
                self._motion_error = str(exc)
                log.warning("倒れの確かめ: %s", exc)
            if not self._following():
                self._to_off()
                return False
            now = self.clock()
        # 通知の確認が終わるまでは定期撮影に戻らず、判断に使った写真を保持する。
        self._state = "asking"
        self._round += 1
        self._ask_id += 1
        self._late_until = 0.0
        self._heard = []
        self._message = MSG_ASKING
        speaking = max((s.estimate("are_you_ok") for s in self.speakers if hasattr(s, "estimate")), default=0.0)
        self._reply_until = now + speaking + self.config.reply_s   # 言い終えてから数える
        log.info("倒れの確かめ: 写真 %d の判定 %.2f で声かけを要求しました（出力先: %s）",
                 self._shot.id, self._shot.verdict.fallen_likelihood,
                 ", ".join(type(speaker).__name__ for speaker in self.speakers))
        self._say("are_you_ok")
        return True

    def _alert(self, reason: str, why: str, heard: str | None = None) -> None:
        shot = self._shot
        v = shot.verdict
        self._kept[shot.id] = shot
        self._alerts.append({"at": shot.at, "description": v.description,
                             "likelihood": v.fallen_likelihood, "shot_id": shot.id, "reason": reason})
        self._state = "alerted"
        self._round += 1
        if not self._relay(reason, why, heard, shot, v):
            self._message = f"家族に連絡しました（モック）：{reason}"
            try:
                self.notifier.send(Alert(shot.at, f"{v.description}（{reason}）", v.fallen_likelihood,
                                         shot.image, shot.content_type))
            except Exception as exc:
                log.exception("notify failed")
                self._message = f"家族への連絡に失敗しました（{type(exc).__name__}）"
        self._say("notified")

    def _relay(self, reason: str, why: str, heard: str | None, shot, v: Verdict) -> bool:
        """見守りにつないでいれば、連絡を見守りに渡す（見守りが /watch に出して、連絡を 1 回送る）。
        渡せたら True。つないでいない・渡すのに失敗したら False（ここの notifier で送る）。"""
        if self.relay is None:
            return False
        try:
            self.relay(Alert(shot.at, v.description, v.fallen_likelihood, shot.image, shot.content_type),
                       why, heard)
        except Exception:
            log.exception("handing the alert to the watch failed; sending it here")
            return False
        self._message = f"{MSG_TOLD_WATCH}：{reason}"
        return True

    def _say(self, name: str) -> None:
        self._speak_error = ""
        for speaker in self.speakers:
            try:
                speaker.say(name)
            except Exception as exc:
                log.exception("speaker failed")
                self._speak_error = f"声を出せませんでした（{type(speaker).__name__}: {type(exc).__name__}）"

    def _to_watching(self, now: float, message: str, checked: bool = False) -> None:
        self._state = "watching"
        self._round += 1
        self._judging = False
        self._message = message
        if checked:
            self._last_check = now

    def _emit(self, kind: str, message: str, shot: _Shot | None = None, **extra) -> None:
        """見守りの記録に出来事を渡す（つないでいなければ何もしない。失敗しても確かめは続ける）。"""
        if self.on_event is None:
            return
        try:
            self.on_event(kind, message, shot, **extra)
        except Exception:
            log.exception("handing an event to the watch failed")

    def _to_off(self) -> None:
        if self._state != "off":
            self._emit(EV_FOLLOW_END, "追尾が終わりました")
        self._state = "off"
        self._round += 1
        self._judging = False
        self._following_since = None
        self._last_check = None
        self._cleared_at = None
        self._late_until = 0.0
        self._message = ""
        self._motion_error = ""
        for speaker in self.speakers:          # 話している途中の声をやめる（止めたら黙る）
            cancel = getattr(speaker, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    log.exception("cancelling a speaker failed")

    # ---------------- 画面へ ----------------
    def snapshot(self, now: float) -> dict:
        with self._lock:
            notes = [self.note, self._message, self._motion_error, self._speak_error]
            notes += [s.last_error for s in self.speakers if getattr(s, "last_error", None)]
            camera = None
            if isinstance(self.camera, StillCamera):
                camera = {"names": self.camera.names(), "current": self.camera.current()}
            page = next((s for s in self.speakers if isinstance(s, PageSpeaker)), None)
            return {
                "state": "off" if self.refuse else self._state,
                "message": " ".join(n for n in notes if n),
                "vision": self.vision_label,
                "listening": not self.refuse and self._accepting(now),
                "reply_left": max(0.0, self._reply_until - now) if self._state == "asking" else None,
                "shot": self._shot.row() if self._shot else None,
                "heard": [dict(h) for h in self._heard],
                "alerts": [dict(a) for a in self._alerts],
                "alert_to": "watch" if self.relay is not None else "mock",
                "say": page.recent() if page else [],
                "camera": camera,
            }

    def shot_image(self, shot_id: int) -> tuple[str, bytes] | None:
        with self._lock:
            for shot in (self._shot, *self._kept.values()):
                if shot is not None and shot.id == shot_id:
                    return shot.content_type, shot.image
            return None


def fall_enabled(env: Mapping[str, str]) -> bool:
    return (env.get("FALL_CHECK") or "1").strip() != "0"


def check_fall_settings(env: Mapping[str, str], kind: str) -> None:
    """起動の最初に、倒れの確かめの設定を確かめる（おかしければ ValueError。ほかの設定と同じ扱い）。"""
    if not fall_enabled(env):
        return
    fall_config(env)
    if "go2" in fall_voices(env, kind):
        go2_speaker_transport(env)
    make_vision(env, lambda: "")
    make_reply_judge(env)


def _default_go2_speaker(env):
    if go2_speaker_transport(env) == "webrtc":
        from voice_ltl.go2_webrtc_speaker import Go2WebRTCSpeaker
        return Go2WebRTCSpeaker(env)
    from voice_ltl.go2_speaker import Go2Speaker, load_sounds
    return Go2Speaker(load_sounds())


def make_fall_check(env: Mapping[str, str], kind: str, track, camera,
                    go2_speaker_factory: Callable[[], object] | None = None) -> FallCheck | None:
    """FALL_CHECK=0 なら None。設定がおかしければ ValueError。kind は fake・gazebo・robot。"""
    if not fall_enabled(env):
        return None
    config = fall_config(env)
    voices = fall_voices(env, kind)
    name_of = getattr(camera, "current", None) or (lambda: "")
    judge, label = make_vision(env, name_of)
    reply_judge = make_reply_judge(env)
    speakers, note = [], ""
    if "go2" in voices:
        try:
            speakers.append(go2_speaker_factory() if go2_speaker_factory else _default_go2_speaker(env))
        except ValueError as exc:
            note = f"{MSG_NO_GO2_SPEAKER} {exc}"
        except Exception:
            log.exception("Go2 のスピーカーを用意できません")
            note = MSG_NO_GO2_SPEAKER
    if "page" in voices or note:
        speakers.append(PageSpeaker())
    # 偽の AI は写真の名前で答えるので、名前の無いカメラ（Gazebo・実機）では使えない
    refuse = MSG_FAKE_VISION_REFUSED if isinstance(judge, FakeVision) and kind != "fake" else None
    check = FallCheck(track, camera, judge, reply_judge, speakers, MockNotifier(), config, label, refuse)
    check.note = note
    return check


_KIND_TEXT = {"ok": "大丈夫", "help": "助けが要る", "unclear": "はっきりしない"}


def reply_message(verdict: ReplyVerdict | None) -> str:
    """追従のページの声の操作に返す文（返事を待つ間に聞こえた声）。"""
    if verdict is None:
        return "返事を待つ時間は終わっていました"
    return f"返事として聞きました（{_KIND_TEXT.get(verdict.kind, verdict.kind)}：{verdict.reason}）"


FALL_WS_PERIOD = 0.5


def add_fall_routes(app, check: FallCheck) -> None:
    """追従のアプリに、倒れの確かめの API と WebSocket を足す（アプリの LocalOnly をそのまま通る）。"""
    import asyncio

    from fastapi import HTTPException, Response, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse
    from pydantic import BaseModel
    from starlette.concurrency import run_in_threadpool

    class TextIn(BaseModel):
        text: str

    class NameIn(BaseModel):
        name: str

    @app.post("/api/fall/reply")
    async def fall_reply(req: TextIn):
        verdict = await run_in_threadpool(check.hear, req.text)
        if verdict is None:
            raise HTTPException(409, "いまは返事を待っていません")
        return {"kind": verdict.kind, "reason": verdict.reason, "by": verdict.by,
                "message": reply_message(verdict)}

    @app.post("/api/fall/ack", status_code=204)
    def fall_ack():
        check.acknowledge(time.monotonic())
        return Response(status_code=204)

    @app.post("/api/fall/camera", status_code=204)
    def fall_camera(req: NameIn):
        if not isinstance(check.camera, StillCamera):
            raise HTTPException(404, "偽のカメラではないので、絵は選べません")
        try:
            check.camera.select(req.name)
        except KeyError:
            raise HTTPException(400, f"その絵はありません：{req.name}") from None
        return Response(status_code=204)

    @app.get("/api/fall/shot/{shot_id}")
    def fall_shot(shot_id: int):
        found = check.shot_image(shot_id)
        if found is None:
            raise HTTPException(404, "この写真はもうありません")
        kind, data = found
        return Response(data, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.get("/api/fall/sound/{name}")
    def fall_sound(name: str):
        filename = PAGE_SOUNDS.get(name)
        if filename is None:
            raise HTTPException(404, "その声はありません")
        return FileResponse(SOUNDS_DIR / filename, media_type="audio/wav")

    @app.websocket("/ws/fall")
    async def fall_ws(socket: WebSocket):
        await socket.accept()
        try:
            while True:
                await socket.send_json(await run_in_threadpool(check.snapshot, time.monotonic()))
                await asyncio.sleep(FALL_WS_PERIOD)
        except (WebSocketDisconnect, OSError):
            pass


def fall_loop(check: FallCheck, stop: threading.Event, period: float = 0.2) -> None:
    """stop が立つまで period ごとに check.step。例外はログに出し、確かめを止めて続ける。"""
    while not stop.is_set():
        try:
            check.step(time.monotonic())
        except Exception:
            log.exception("fall check step failed")
            try:
                check.stop()
            except Exception:
                log.exception("fall check stop failed")
        stop.wait(period)
