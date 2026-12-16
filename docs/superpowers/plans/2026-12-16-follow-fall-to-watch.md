# 追従中の倒れを見守りの画面で知らせる 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 追従中の倒れの確かめ（`FallCheck`）が連絡すると決めたら、見守り（`Watch`）の「お知らせ」として `/watch` の赤い画面に出し、連絡（モック）は見守りから 1 回だけ送る。確認はどちらの画面からでも両方に伝わる。

**Architecture:** `Watch` に外から倒れを受ける入口 `report_follow_fall` と、確認を知らせる先 `on_follow_ack` を足す。`FallCheck` には連絡の渡し先 `relay` と確認の知らせ先 `on_ack` を足す。両者は互いを import せず、`follow.py` の `link_fall_to_watch` が属性をつなぐ。画面は `watch_view.js` の文だけを変える。

**Tech Stack:** Python 3.10（ROS Humble のイメージ）、FastAPI、pytest。画面は素の JavaScript で、テストはホストの node（`node --test`）。

**Spec:** [docs/superpowers/specs/2026-12-16-follow-fall-to-watch-design.md](../specs/2026-12-16-follow-fall-to-watch-design.md)

## Global Constraints

- 赤い画面を出すのは、追従の確かめが**連絡すると決めたとき**だけ（返事なし・写真で確かめられない・「助けて」など）。AI の最初の判断では出さない。
- 連絡（`MockNotifier.send`）は、見守りがあるときは**見守りから 1 回だけ**。`FallCheck` の notifier では送らない。
- 見守りが無いとき（`watch is None`）は、`FallCheck` が今までどおり自分の notifier で送る。
- 追従から来たお知らせは、止める操作（`motion.stop_count()` が増える）では消さない。家族の確認まで出す。その間に止める操作があったら、確認のあとは `off`。
- 見守り自身のお知らせの動き（止める操作で消える など）は**変えない**。
- 相手を呼ぶのは、必ず自分のロックの外。ただし `FallCheck._alert` から `relay` を呼ぶのは `FallCheck` のロックの中でよい（向きは「追従 → 見守り」だけで、`Watch` はロックの中で `FallCheck` を呼ばない）。
- 人の写真をリポジトリに入れない。`env.txt` の中身を出さない（`docker compose config` を流さない）。
- テストはファイルを指定して 1 つずつ流す：`MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps follow python3 -m pytest -q -p no:xdist <file>`。JS は `node --test tests/js/`。

## Review Focus

1. **両方の確認ボタンがほぼ同時に押される**（家族が `/watch`、そばの人が追従のページ）→ 固まらず、両方 1 回ずつ戻る。→ Task 3 のスレッドのテスト。
2. **「止まって」がお知らせ中に聞こえる** → 赤い画面は残り、確認のあとは `off`。→ Task 1。
3. **見守りの連絡（モック）が例外を出す** → `/watch` は赤いまま、`message` が「家族への連絡に失敗しました」で始まる（画面の `alarm-fail` が出る）。→ Task 1。
4. **見守りへの受け渡し自体が例外を出す** → 知らせを落とさず、`FallCheck` が自分の notifier で送る。→ Task 2。
5. **家の見回しのお知らせ中に追従のお知らせが重なる** → 家族の確認で両方消えて `waiting`。追従のページの確認では家のお知らせは残る。→ Task 1。

---

### Task 1: 見守りが追従の倒れを受ける（`watch.py`）

**Files:**
- Modify: `voice_ltl/watch.py`（定数・`Watch.__init__`・`acknowledge`・`stop` まわり・`_motion_stopped`・`_record`、新しいメソッド 2 つ）
- Test: `tests/test_watch.py`（末尾に足す）

**Interfaces:**
- Produces:
  - 定数：`SOURCE_FOLLOW = "follow"`、`FOLLOW_LABEL = "追従中"`、`MSG_FOLLOW_ALERTED = "追従中の転倒を確認し、メール通知のモックを記録しました"`、`MSG_ACK = "連絡を見て、様子を確認しました"`（今の文字列を定数にする）、`MSG_ACK_ON_FOLLOW_PAGE = "追従のページで様子を確認しました"`
  - `Watch.on_follow_ack: Callable[[], None] | None`（既定 None）。追従から来たお知らせを `/watch` で確認したとき、ロックの外で 1 回呼ぶ
  - `Watch.report_follow_fall(self, alert: Alert, why: str, heard: str | None = None) -> None`
  - `Watch.acknowledge(self, now: float, relay: bool = True) -> None`（`relay=False` なら `on_follow_ack` を呼ばない）
  - `Watch.acknowledge_follow(self, now: float) -> None`（追従のページからの確認。`on_follow_ack` は呼ばない）
  - お知らせ（snapshot の `alerts` の要素）と記録の `alert` の出来事に、追従から来たときだけ `source="follow"`・`why`・`heard` のキーがつく

**中身（決めたこと）:**
- 新しいフィールド：`_resume: str | None`（追従のお知らせで `alerted` に入ったとき、確認のあとに戻る状態 `"off"` か `"waiting"`。家の見回しのお知らせで入ったときは None）、`_follow_pending: bool`。
- `report_follow_fall`：ロックの中で、`_Shot(id=_next_id, label=FOLLOW_LABEL, at=alert.at, content_type, image, verdict=Verdict(True, alert.likelihood, alert.description), error=None)` を作って `_kept` に入れる。`_alerts` に `{"at", "description", "likelihood", "shot_id", "source": SOURCE_FOLLOW, "why", "heard"}` を足す。`alerted` でなかったら `_resume` を、今が `off` なら `"off"`、そうでなければ `"waiting"` にする（`scanning`・`confirming` の途中でも `"waiting"`）。`_state="alerted"`・`_phase=None`・`_message=MSG_FOLLOW_ALERTED`・`_follow_pending=True`。`notifier.send(alert)` を `try` で送り、失敗したら `_message = f"家族への連絡に失敗しました（{type(exc).__name__}）"`（`_alert` と同じ文）。最後に `_record(EV_ALERT, _message, [shot], source=SOURCE_FOLLOW, why=why, heard=heard)`。
- `_record(self, kind, message, shots=(), **extra)`：`extra` を出来事の dict に足す。
- `acknowledge(now, relay=True)`：`alerted` のときだけ。`_resume == "off"` なら `_state="off"`・`_phase=None`・`_message=""`（`EV_STOP` は書かない）、それ以外は今と同じ `_to_waiting(now, "")`。`_record(EV_ACK, MSG_ACK)`。`_follow_pending` だったら、ロックを出てから `relay` かつ `on_follow_ack` があれば呼ぶ（例外はログだけ）。`_resume`・`_follow_pending` は消す。
- `acknowledge_follow(now)`：`_follow_pending` でなければ何もしない。`_resume is None`（家のお知らせも出ている）なら `_follow_pending=False` だけ。それ以外は `acknowledge` と同じ戻り方で、記録の文は `MSG_ACK_ON_FOLLOW_PAGE`。
- `_motion_stopped`：止めの数が変わったとき、`_state == "alerted"` かつ `_follow_pending` なら `_to_off` を呼ばずに `_resume = "off"` として True を返す。
- `stop()`（画面の「見守りを止める」・close）：今どおり `off` に。`_resume`・`_follow_pending` も消す。`on_follow_ack` は呼ばない。

- [ ] **Step 1: 失敗するテストを書く**（`Rig` は今のものを使う。`Alert` は `voice_ltl.notify` から）

```python
def follow_alert(t=1000.0):
    return Alert(t, "床に横になっている人", 0.8, b"img-follow", "image/jpeg")

def test_follow_fall_turns_the_watch_red_and_notifies_once():
    rig = Rig()
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    snap = rig.snap()
    assert snap["state"] == "alerted" and snap["message"] == MSG_FOLLOW_ALERTED
    a = snap["alerts"][-1]
    assert (a["source"], a["why"], a["heard"], a["likelihood"]) == ("follow", "no_reply", None, 0.8)
    assert rig.watch.shot_image(a["shot_id"]) == ("image/jpeg", b"img-follow")
    assert len(rig.notifier.sent) == 1
    ev = rig.watch.history()["events"][-1]
    assert ev["kind"] == "alert" and ev["source"] == "follow" and ev["shots"][0]["label"] == FOLLOW_LABEL

def test_follow_alert_ack_goes_back_to_off_when_the_watch_was_off():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "help", "助けて")
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "off" and calls == [1]
    assert [e["kind"] for e in rig.watch.history()["events"]] == ["alert", "ack"]

def test_follow_alert_ack_goes_back_to_waiting_when_watching():
    rig = Rig()
    rig.watch.start(0.0); rig.run(10)            # 一周して waiting
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "waiting" and rig.snap()["next_scan_in"] > 0

def test_a_stop_does_not_clear_a_follow_alert_and_ack_then_stays_off():
    rig = Rig()
    rig.watch.start(0.0); rig.run(10)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.driver.stop(); rig.run(1)
    assert rig.state() == "alerted"
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "off"

def test_failed_notify_is_shown_on_a_follow_alert():
    rig = Rig()
    rig.watch.notifier = BrokenNotifier()        # send で RuntimeError
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    assert rig.state() == "alerted" and rig.snap()["message"].startswith("家族への連絡に失敗しました")

def test_follow_page_ack_clears_only_the_follow_alert():
    rig = Rig([0.0, 0.0, 0.5, 0.7], WatchConfig(confirm_s=1.0))
    rig.watch.start(0.0); rig.run(10)
    assert rig.state() == "alerted"              # 家の見回しのお知らせ
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge_follow(rig.t)
    assert rig.state() == "alerted"              # 家のお知らせは残る
    rig.watch.acknowledge(rig.t)
    assert rig.state() == "waiting"

def test_follow_page_ack_alone_does_not_call_back():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.acknowledge_follow(rig.t)
    assert rig.state() == "off" and calls == []
    assert rig.watch.history()["events"][-1]["message"] == MSG_ACK_ON_FOLLOW_PAGE

def test_stop_button_clears_a_follow_alert_without_calling_back():
    rig = Rig()
    calls = []
    rig.watch.on_follow_ack = lambda: calls.append(1)
    rig.watch.report_follow_fall(follow_alert(), "no_reply")
    rig.watch.stop()
    assert rig.state() == "off" and calls == []
```

`BrokenNotifier` はテストファイルに足す小さなクラス（`send` で `RuntimeError("smtp down")`）。

- [ ] **Step 2: 失敗を確かめる**

Run: `MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps follow python3 -m pytest -q -p no:xdist tests/test_watch.py`
Expected: 新しいテストが `ImportError`（`MSG_FOLLOW_ALERTED` など）か `AttributeError` で失敗する

- [ ] **Step 3: 上の「中身」のとおり `watch.py` を変える**

- [ ] **Step 4: 通ることを確かめる**

Run: Step 2 と同じ
Expected: 全部 PASS（前からのテストも）

- [ ] **Step 5: コミット**

```bash
git add voice_ltl/watch.py tests/test_watch.py
git commit -m "feat(watch): 追従中の倒れを見守りのお知らせとして受ける"
```

### Task 2: 追従の確かめが連絡を見守りに渡す（`follow_fall.py`・`follow_fall.js`）

**Files:**
- Modify: `voice_ltl/follow_fall.py`（定数、`FallCheck.__init__`・`hear`・`acknowledge`・`_alert`・`snapshot`、`_alert` を呼ぶ 3 か所）
- Modify: `voice_ltl/static/follow_fall.js`（11 行・104 行・169 行の「モック」の文）
- Test: `tests/test_follow_fall.py`（末尾に足す）

**Interfaces:**
- Consumes: なし（`Watch` を import しない）
- Produces:
  - 定数：`WHY_NO_REPLY = "no_reply"`、`WHY_NO_PHOTO = "no_photo"`、`WHY_HELP = "help"`、`MSG_TOLD_WATCH = "見守りの画面に知らせました"`
  - `FallCheck.relay: Callable[[Alert, str, str | None], None] | None`（既定 None）
  - `FallCheck.on_ack: Callable[[], None] | None`（既定 None）
  - `FallCheck.acknowledge(self, now: float, relay: bool = True) -> None`（`alerted` から戻したときだけ、ロックの外で `on_ack` を呼ぶ。`relay=False` なら呼ばない）
  - snapshot に `"alert_to": "watch"`（`relay` があるとき）か `"mock"`

**中身（決めたこと）:**
- `_alert(self, reason: str, why: str, heard: str | None = None)`。呼ぶ所：「助けて」系 → `self._alert(f"「{text}」と言っています", WHY_HELP, text)`、写真で確かめられない 2 か所 → `WHY_NO_PHOTO`、返事なし → `WHY_NO_REPLY`。
- `relay` があるとき：`Alert(shot.at, v.description, v.fallen_likelihood, shot.image, shot.content_type)`（説明に理由をつけない）を `relay(alert, why, heard)` で渡し、`_message = f"{MSG_TOLD_WATCH}：{reason}"`。`relay` が例外を出したら、ログに出し、今までの形（説明に理由をつけた Alert）を `self.notifier.send` で送る（失敗の文も今と同じ）。
- `relay` が無いときは今と同じ。Go2 の「ご家族に連絡しました」の声（`_say("notified")`）はどちらでも出す。
- `_alerts` の要素はそのまま（`reason` を持つ）。
- `follow_fall.js`：`alert_to === "watch"` のとき、状態の文を「見守りの画面（/watch）に知らせました」、連絡の見出しを「連絡」、一覧の行を「`<時刻>` 見守りの画面に知らせました：`<説明>`（`<理由>`）」にする。`"mock"` のときは今の文のまま。

- [ ] **Step 1: 失敗するテストを書く**

```python
def relayed_rig(**kw):
    rig = Rig(**kw)
    rig.relayed = []
    rig.check.relay = lambda alert, why, heard: rig.relayed.append((alert, why, heard))
    return rig

def test_silence_alert_goes_to_the_watch_not_the_mail():
    rig = relayed_rig(script=[0.9, 0.7])
    rig.stop_here(); rig.run(3.2); rig.run(15.5)
    assert rig.state() == "alerted" and rig.notifier.sent == []
    (alert, why, heard), = rig.relayed
    assert (why, heard) == ("no_reply", None) and "返事" not in alert.description
    assert rig.snap()["message"].startswith("見守りの画面に知らせました：返事がありません")
    assert rig.snap()["alert_to"] == "watch" and "notified" in rig.speaker.said

def test_help_reply_is_relayed_with_what_was_heard():
    rig = relayed_rig(script=[0.9], replies=[])
    rig.run(0.5); rig.stop_here(); rig.run(3.2)
    rig.check.hear("助けて")
    assert [(w, h) for _, w, h in rig.relayed] == [("help", "助けて")]

def test_a_broken_relay_falls_back_to_the_mail():
    rig = Rig(script=[0.9, 0.7])
    def broken(*a): raise RuntimeError("watch down")
    rig.check.relay = broken
    rig.stop_here(); rig.run(3.2); rig.run(15.5)
    assert rig.state() == "alerted" and len(rig.notifier.sent) == 1
    assert "返事がありません" in rig.notifier.sent[0].description

def test_acknowledge_tells_the_other_side_once():
    rig = asking_rig(replies=[])
    calls = []
    rig.check.on_ack = lambda: calls.append(1)
    rig.check.hear("助けて")
    rig.check.acknowledge(rig.t)
    rig.check.acknowledge(rig.t)                 # alerted でないので 2 回目は何もしない
    assert rig.state() == "watching" and calls == [1]

def test_acknowledge_from_the_watch_does_not_call_back():
    rig = asking_rig(replies=[])
    calls = []
    rig.check.on_ack = lambda: calls.append(1)
    rig.check.hear("助けて")
    rig.check.acknowledge(rig.t, relay=False)
    assert rig.state() == "watching" and calls == []

def test_without_relay_nothing_changes():
    rig = Rig(script=[0.9, 0.7])
    rig.stop_here(); rig.run(3.2); rig.run(15.5)
    assert len(rig.notifier.sent) == 1 and rig.snap()["alert_to"] == "mock"
```

- [ ] **Step 2: 失敗を確かめる**

Run: `MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps follow python3 -m pytest -q -p no:xdist tests/test_follow_fall.py`
Expected: 新しいテストが失敗する（`relay` が使われない、`alert_to` が無い など）

- [ ] **Step 3: 上の「中身」のとおり `follow_fall.py` と `follow_fall.js` を変える**

- [ ] **Step 4: 通ることを確かめる**

Run: Step 2 と同じ。続けて `tests/test_follow_fall_app.py` も同じ形で流す
Expected: 全部 PASS

- [ ] **Step 5: コミット**

```bash
git add voice_ltl/follow_fall.py voice_ltl/static/follow_fall.js tests/test_follow_fall.py
git commit -m "feat(follow_fall): 連絡を見守りに渡し、確認を伝え合えるようにする"
```

### Task 3: 追従と見守りをつなぐ（`follow.py`）

**Files:**
- Modify: `voice_ltl/follow.py`（`start_watch` の下に関数を足し、main で `start_watch` のあとに呼ぶ）
- Create: `tests/test_follow_fall_watch.py`

**Interfaces:**
- Consumes: Task 1 の `Watch.report_follow_fall`・`acknowledge(relay=)`・`acknowledge_follow`・`on_follow_ack`、Task 2 の `FallCheck.relay`・`on_ack`・`acknowledge(relay=)`・`clock`
- Produces: `link_fall_to_watch(fall, watch, clock: Callable[[], float] = time.monotonic) -> None`
  - `fall.relay = watch.report_follow_fall`
  - `fall.on_ack = lambda: watch.acknowledge_follow(clock())`
  - `watch.on_follow_ack = lambda: fall.acknowledge(fall.clock(), relay=False)`
- main：`watch = start_watch(...)` のあと、`fall is not None and watch is not None` のときだけ `link_fall_to_watch(fall, watch)` を呼び、`log.info("倒れの確かめの知らせは見守りの画面（/watch）に出します")`。

- [ ] **Step 1: 失敗するテストを書く**（`tests.test_follow_fall` の `Rig`・`asking_rig` と `tests.test_watch` の `Rig` を使う。時計は追従側の `t` に合わせる）

```python
from tests.test_follow_fall import Rig as FallRig
from tests.test_watch import Rig as WatchRig
from voice_ltl.follow import link_fall_to_watch

def linked(script=(0.9, 0.7)):
    fall, watch = FallRig(script=list(script)), WatchRig()
    link_fall_to_watch(fall.check, watch.watch, clock=lambda: fall.t)
    return fall, watch

def to_alert(fall):
    fall.stop_here(); fall.run(3.2); fall.run(15.5)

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
        a.start(); b.start(); a.join(2); b.join(2)
        assert not a.is_alive() and not b.is_alive()
        assert watch.state() == "off" and fall.state() == "watching"
```

- [ ] **Step 2: 失敗を確かめる**

Run: `MSYS_NO_PATHCONV=1 docker compose run --rm --no-deps follow python3 -m pytest -q -p no:xdist tests/test_follow_fall_watch.py`
Expected: `ImportError: cannot import name 'link_fall_to_watch'`

- [ ] **Step 3: `link_fall_to_watch` を足し、main でつなぐ**

- [ ] **Step 4: 通ることを確かめる**

Run: Step 2 と同じ。続けて `tests/test_follow_watch.py` も同じ形で流す
Expected: 全部 PASS

- [ ] **Step 5: コミット**

```bash
git add voice_ltl/follow.py tests/test_follow_fall_watch.py
git commit -m "feat(follow): 追従の倒れの確かめを見守りにつなぐ"
```

### Task 4: `/watch` の文（`watch_view.js`・`watch.html`）

**Files:**
- Modify: `voice_ltl/static/watch_view.js`（`alarmView`、`eventView` の `"alert"`）
- Modify: `voice_ltl/static/watch.html`（「この画面について」の 1 段落目の末尾）
- Test: `tests/js/watch_view.test.js`（末尾に足す）

**Interfaces:**
- Consumes: Task 1 のお知らせ・出来事の `source`・`why`・`heard`

**文（決めたこと。そのまま使う）:**
- `alarmView`：いちばん新しいお知らせが `source === "follow"` のとき、`text` を次にする（`when` は今と同じ `hm(alert.at)`、`start` = `` `${when}、一緒に歩いていた方が倒れているように見えたので、Go2 が声をかけ` ``）
  - `no_reply`：`` `${start}ましたが、返事がありませんでした。` ``
  - `no_photo`：`` `${start}ましたが、返事がありませんでした。もう一度撮った写真では確かめられませんでした。` ``
  - `help`：`` `${start}たところ、「${heard}」と言っています。` ``
  - そのほか：`` `${when}、一緒に歩いていた方が倒れているように見えます。` ``
  - `caption`・`shotId`・`failed` は今と同じ作り方。
- `eventView` の `"alert"`：`ev.source === "follow"` なら、成功は「歩いている途中で倒れたのを確かめ、ご家族に知らせました（試作）。」、失敗は「歩いている途中で倒れたのを確かめましたが、ご家族への連絡に失敗しました。」。
- `watch.html`：1 段落目の末尾に「Go2 が人について歩いている間に倒れたときも、ここでお知らせします。」を足す。

- [ ] **Step 1: 失敗するテストを書く**

```js
test("alarm text for a fall seen while walking together", () => {
  const t = at(16, 14, 5);
  const snap = (why, heard = null) => ({ state: "alerted", message: "", alerts: [
    { at: t, description: "床に横になっている人", likelihood: 0.8, shot_id: 7, source: "follow", why, heard }] });
  const start = "14:05、一緒に歩いていた方が倒れているように見えたので、Go2 が声をかけ";
  assert.equal(alarmView(snap("no_reply"), []).text, `${start}ましたが、返事がありませんでした。`);
  assert.equal(alarmView(snap("help", "助けて"), []).text, `${start}たところ、「助けて」と言っています。`);
  assert.match(alarmView(snap("no_photo"), []).text, /写真では確かめられませんでした。$/);
  assert.equal(alarmView(snap("other"), []).text, "14:05、一緒に歩いていた方が倒れているように見えます。");
  const a = alarmView(snap("no_reply"), []);
  assert.equal(a.shotId, 7);
  assert.equal(a.caption, "14:05 の写真　AI の見立て：床に横になっている人");
});

test("a fall seen while walking is its own line in the history", () => {
  assert.equal(eventView(ev("alert", at(16, 14, 5), { source: "follow" })).text,
    "歩いている途中で倒れたのを確かめ、ご家族に知らせました（試作）。");
  assert.equal(eventView(ev("alert", at(16, 14, 5))).text, "倒れているのを確かめ、ご家族に知らせました（試作）。");
});
```

- [ ] **Step 2: 失敗を確かめる**

Run: `node --test tests/js/`
Expected: 新しい 2 つが失敗し、ほかは通る

- [ ] **Step 3: 上の文のとおり `watch_view.js` と `watch.html` を変える**

- [ ] **Step 4: 通ることを確かめる**

Run: `node --test tests/js/`
Expected: 全部 pass

- [ ] **Step 5: コミット**

```bash
git add voice_ltl/static/watch_view.js voice_ltl/static/watch.html tests/js/watch_view.test.js
git commit -m "feat(watch): 追従中の倒れのお知らせの文を出す"
```

### Task 5: 偽の Go2 で最後まで通す・まとめのテスト

**Files:** なし（直すものが見つかったら、その Task のファイル）

- [ ] **Step 1:** 関係するテストを 1 ファイルずつ流す：`tests/test_watch.py`・`tests/test_follow_fall.py`・`tests/test_follow_fall_app.py`・`tests/test_follow_watch.py`・`tests/test_follow_fall_watch.py`。Expected: 全部 PASS。
- [ ] **Step 2:** 偽の Go2 で立ち上げる：`docker compose --profile fake up`（`FALL_VISION`・`WATCH_VISION` は偽物のまま）。追従のページ（http://localhost:8810）で偽のリモコンを動かして追従させ、カメラの絵を「倒れている人」にして止め、返事をしない。
- [ ] **Step 3:** 確かめる：
  - `/watch` が赤くなる
  - 文が「…声をかけましたが、返事がありませんでした。」
  - 写真が出る
  - 記録に「歩いている途中で倒れたのを確かめ…」が出る
  - ログの「メールを送ります（モック）」が 1 回だけ
- [ ] **Step 4:** `/watch` で「様子を確認しました」を押し、`/watch` が戻ること、追従のページの確かめも「見守り中」に戻ることを確かめる。次は逆に、追従のページの「確認した」から確かめる。
- [ ] **Step 5:** 立ち上げたコンテナを止める（`docker compose --profile fake down`）。
