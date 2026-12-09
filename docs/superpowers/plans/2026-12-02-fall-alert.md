# 見守り（倒れた人に気づいて家族に知らせる）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 声の操作のサーバーに「見守り」を足す。Go2 がその場で見回して前のカメラの写真を画像対応の AI に送り、倒れている人がいれば 30 秒後に確かめてから、家族へ連絡（今回はモック）する。

**Architecture:** 見守りは `voice_ltl/server.py` と同じプロセスで、自分のスレッド（0.2 秒ごとの `Watch.step(now)`）で動く。旋回は Session の新しい入口 `submit_formula("F turned_left", ...)` で、声の指示と同じ確認・監督器・実行器を通す。カメラ・AI・連絡は小さな差し替え口（`latest()`・`judge(image, ctype)`・`send(alert)`）で、偽物と本物を入れ替える。

**Tech Stack:** Python 3.10（ROS 2 Humble のコンテナ）、FastAPI、httpx、numpy、pytest 8。新しい依存は足さない。

**Spec:** `docs/superpowers/specs/2026-12-02-fall-alert-design.md`（実装する人は先に読む）

## Global Constraints

- Python の新しい依存は足さない（`httpx`・numpy・標準ライブラリで足りる）。
- 見守りを使わないとき、今の声の操作・追尾・既存テストの動きを変えない。`create_app` などの今の引数は変えず、足すのはキーワード引数（既定 `None`）だけ。
- 既定値：`WATCH_VISION=fake`、`VISION_MODEL=google/gemini-3-flash-preview`、`WATCH_INTERVAL_S=60`、`WATCH_CONFIRM_S=30`、`WATCH_SUSPECT=0.4`、`WATCH_MIN_CONFIDENCE=0.6`。一周 4 枚・旋回 3 回、写真は旋回が終わって 0.5 秒後より新しいもの、新しい写真を待つのは 3 秒まで。
- 連絡のモックのログの形：`【ここで送信処理】家族へ連絡: <HH:MM:SS> <説明>（見込み 0.xx）`。
- ログ・画面・git に、API キーも画像の base64 も出さない。人の写真をリポジトリに入れない（`watch_samples/` は `.gitignore`）。
- 画面とログの文は日本語。コードのコメントとコミットメッセージは、このリポジトリの慣習どおり（コメントは日本語か英語、コミットは英語の Conventional Commits）。
- テストはコンテナの中で、**足したテストのファイルだけ**流す：`docker compose run --rm --no-deps app python3 -m pytest -q <ファイル>`。全部のテストを流すのは利用者に確かめてから（利用者の PC はメモリが少ない）。Docker Desktop が止まっていたら、起動してよいか利用者に確かめる。

## Review Focus

1. **文字起こし中の声の指示**：見守りが旋回を頼んだせいで、まだ文字起こし中の録音が「後から来た入力が先に届いた」として捨てられる。→ Task 1・Task 5 のテストで、`transcribing` の間は旋回を頼まないことを確かめる。
2. **止めたあと**：「止まって」・停止ボタンのあと、確かめ待ちや見回しの途中から見守りがまた Go2 を動かす、または連絡を出す。→ Task 5 のテスト（各状態で止める）。
3. **古い写真**：旋回前の写真や回っている途中の写真を判断に使う。→ Task 5 のテスト（時刻が古い写真では判断しない、3 秒で失敗になる）。
4. **AI の失敗を黙って「倒れていない」にする**：HTTP のエラー・時間切れ・形の違う JSON で、見守りが何も言わずに次へ進む。→ Task 3（`VisionError`）と Task 5（失敗が `message` に出て連絡しない）。
5. **秘密と画像の漏れ**：AI のエラー経路のログに、送った本文（base64）や API キーが出る。→ Task 3 のテスト（`caplog` に base64 とキーが無い）。

---

### Task 1: Session に「式を直接渡す入口」と、見守りが使う小さな窓口を足す

**Files:**
- Modify: `voice_ltl/session.py`（`_ACTIVE` の近く・`submit_text` の近く・`_stop`・`_run`・`_translate` の近く）
- Test: `tests/test_session_formula.py`（新規）

**Interfaces:**
- Produces:
  - `BUSY: tuple[str, ...] = _ACTIVE + ("transcribing",)`（モジュールの定数）
  - `Session.status(self) -> str`：`snapshot()["status"]` と同じ規則（文字起こし中なら `"transcribing"`）。
  - `Session.generation(self) -> int`：今の `_gen`。
  - `Session.submit_formula(self, formula: str, label: str) -> int | None`：`status()` が `BUSY` のどれかなら何もせず `None`。そうでなければ `submit_text` と同じ受け付け（`_accept_text(label, None, self._arrive())`）をして、ジョブ `("formula", gen, (label, formula, scene))` を出し、`gen` を返す。受け付けが断られたら（`_accept_text` が `None`）`None`。
  - `Session.add_stop_listener(self, fn: Callable[[], None]) -> None`：`_stop` の最後に、登録順に `fn()` を呼ぶ。**fn はロックを取ってはいけない**（Session のロックを持ったまま呼ぶため）。例外はログに出して握りつぶす。
- `_run` に `kind == "formula"` を足し、`self._produce(key, self._translate_formula, *payload)` を呼ぶ。`_translate_formula(self, text, formula, scene) -> _Outcome` は `translate(text, lambda prompt, schema: {"formula": formula, "unsupported": []}, max_tries=1, scene=scene)` を `_translate` と同じ扱い（`LLMError`・`tr.ok`）で包む。`self.llm` は使わない。

- [ ] **Step 1: 失敗するテストを書く**

`tests/test_session.py` の `llm_for`・`make`・`drive` と同じ補助（`DirectSimLink(SimGo2())`、`Session(..., background=False)`）を、このファイルの中に写して置く（import は `tests/test_session.py` の先頭と同じ。`STOP_MOVE` は `go2_nl_control.actions` から）。

```python
def test_submit_formula_turns_without_llm(tmp_path):
    llm = FakeLLM([])                      # 呼ばれたら空で失敗する
    sess, link = make(tmp_path, llm)
    gen = sess.submit_formula("F turned_left", "（見守り）左に回る")
    assert gen == sess.generation()
    drive(sess, link, 30)
    assert sess.status() == "done"
    assert llm.prompts == []
    assert sess.snapshot()["formula"] == "F turned_left"

@pytest.mark.parametrize("busy", ["thinking", "executing", "waiting", "transcribing"])
def test_submit_formula_refused_while_busy(tmp_path, monkeypatch, busy):
    sess, _ = make(tmp_path, FakeLLM([]))
    monkeypatch.setattr(sess, "status", lambda: busy)
    before = sess.generation()
    assert sess.submit_formula("F turned_left", "（見守り）") is None
    assert sess.generation() == before

def test_status_matches_snapshot_while_transcribing(tmp_path):
    gate = threading.Event()
    def transcribe(audio):
        gate.wait(5); return "挨拶して"
    sess = Session(DirectSimLink(SimGo2()), llm_for("F hello"), transcribe, tmp_path, background=True)
    sess.submit_audio(b"x")
    # 作業スレッドが文字起こしに入るまで最長 2 秒待つ
    assert sess.status() == sess.snapshot()["status"] == "transcribing"
    gate.set()

def test_stop_listeners_called_on_button_and_stop_word(tmp_path):
    sess, _ = make(tmp_path, FakeLLM([]))
    calls = []
    sess.add_stop_listener(lambda: calls.append("a"))
    sess.stop(); sess.submit_text("止まって")
    assert calls == ["a", "a"]

def test_stop_listener_exception_does_not_break_stop(tmp_path):
    sess, link = make(tmp_path, FakeLLM([]))
    sess.add_stop_listener(lambda: 1 / 0)
    sess.stop()
    assert sess.status() == "idle" and link.sim.accepted[-1] == STOP_MOVE

def test_new_voice_instruction_supersedes_formula(tmp_path):
    sess, link = make(tmp_path, llm_for("F hello"))
    gen = sess.submit_formula("F turned_left", "（見守り）")
    drive(sess, link, 1)
    sess.submit_text("挨拶して")
    assert sess.generation() != gen
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_session_formula.py`
Expected: FAIL（`AttributeError: 'Session' object has no attribute 'submit_formula'` など）

- [ ] **Step 3: 上の Interfaces のとおりに実装する**

- [ ] **Step 4: 通ることを確かめる。既存の Session のテストも流す**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_session_formula.py tests/test_session.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/session.py tests/test_session_formula.py
git commit -m "feat(session): submit a formula without the LLM, and stop listeners"
```

---

### Task 2: 決まった画像を返す偽のカメラと、描いた絵 3 枚

**Files:**
- Modify: `voice_ltl/camera.py`（末尾に足す）
- Modify: `.gitignore`（`watch_samples/` を足す）
- Test: `tests/test_camera.py`（足す）

**Interfaces:**
- Produces（`voice_ltl/camera.py`）:
  - `PLACEHOLDER_NAMES = ("fallen_person", "standing_person", "empty_room")`
  - `placeholder_images() -> dict[str, tuple[str, bytes]]`：名前 → `("image/png", PNG)`。numpy で 320×240 を描き、今の `png_bytes` で PNG にする。床と壁の色を分け、立っている人は縦長の胴＋丸い頭、倒れている人は床の上の横長の胴＋頭、誰もいない部屋は床と壁だけ。
  - `load_still_images(folder: Path) -> dict[str, tuple[str, bytes]]`：`folder` の `*.png`・`*.jpg`・`*.jpeg`（大文字の拡張子も）を、ファイル名の stem → `(Content-Type, bytes)`。フォルダが無ければ `{}`。
  - `class StillCamera`：`__init__(self, images: dict[str, tuple[str, bytes]], current: str)`（`current` が無い名前なら `KeyError`）、`names(self) -> list[str]`（並べた順）、`current(self) -> str`、`select(self, name: str) -> None`（無い名前は `KeyError`）、`latest(self) -> tuple[float, str, bytes]`（`(time.monotonic(), ctype, data)`。呼ぶたびに今の時刻）、`close(self) -> None`。スレッドから呼ばれるので、選択の読み書きは `threading.Lock` で守る。
- 既存の `sim_core.FakeCamera` とは別の名前（`StillCamera`）にする。

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_placeholder_images_are_three_pngs():
    imgs = camera.placeholder_images()
    assert tuple(imgs) == camera.PLACEHOLDER_NAMES
    for ctype, data in imgs.values():
        assert ctype == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"

def test_load_still_images_reads_jpeg_and_png(tmp_path):
    (tmp_path / "fallen_kitchen.JPG").write_bytes(b"\xff\xd8jpeg")
    (tmp_path / "note.txt").write_text("x")
    assert camera.load_still_images(tmp_path) == {"fallen_kitchen": ("image/jpeg", b"\xff\xd8jpeg")}
    assert camera.load_still_images(tmp_path / "missing") == {}

def test_still_camera_select_and_latest(monkeypatch):
    cam = camera.StillCamera({"a": ("image/png", b"A"), "b": ("image/jpeg", b"B")}, "a")
    monkeypatch.setattr(camera.time, "monotonic", lambda: 12.5)
    assert cam.latest() == (12.5, "image/png", b"A")
    cam.select("b")
    assert cam.current() == "b" and cam.latest()[1:] == ("image/jpeg", b"B")
    with pytest.raises(KeyError):
        cam.select("zzz")
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_camera.py`
Expected: FAIL（`placeholder_images` が無い）

- [ ] **Step 3: 実装し、`.gitignore` に `watch_samples/` を足す**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_camera.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/camera.py tests/test_camera.py .gitignore
git commit -m "feat(camera): still camera with drawn placeholder images for the watch"
```

---

### Task 3: 画像を AI に送る（`vision.py`）と偽の AI

**Files:**
- Create: `voice_ltl/vision.py`
- Test: `tests/test_vision.py`

**Interfaces:**
- Consumes: `voice_ltl.llm` の `_post`・`OPENROUTER_URL`・`_FENCE`・`_matches_schema`・`_redacted_head`・`LLMError`。
- Produces:
  - `@dataclass(frozen=True) class Verdict: person_visible: bool; fallen_likelihood: float; description: str`
  - `class VisionError(Exception)`：利用者に見せる日本語の短い文。
  - `Judge = Callable[[bytes, str], Verdict]`（画像のバイト列、Content-Type）
  - `VERDICT_SCHEMA`：`{"type":"object","properties":{"person_visible":{"type":"boolean"},"fallen_likelihood":{"type":"number"},"description":{"type":"string"}},"required":[...3 つ],"additionalProperties":False}`
  - `class OpenRouterVision`：`__init__(self, api_key: str, model: str, timeout_s: float = 30.0, post=_post, url: str = OPENROUTER_URL)`、`__call__(self, image: bytes, content_type: str) -> Verdict`。
  - `class FakeVision`：`__init__(self, name_of: Callable[[], str])`、`__call__(image, content_type) -> Verdict`。名前が `fallen` で始まれば `Verdict(True, 0.9, "（偽の AI）床に人が倒れています")`、`empty` で始まれば `Verdict(False, 0.0, "（偽の AI）人は写っていません")`、それ以外は `Verdict(True, 0.05, "（偽の AI）人が立っています")`。
  - `make_vision(env: Mapping[str, str], name_of: Callable[[], str]) -> tuple[Judge, str]`：`WATCH_VISION`（空なら `fake`）が `fake` なら `(FakeVision(name_of), "偽物（画像の名前で判断）")`、`openrouter` なら `(OpenRouterVision(key, model), f"OpenRouter（{model}）")`。`model` は `VISION_MODEL`（空なら `google/gemini-3-flash-preview`）。`openrouter` で `OPENROUTER_API_KEY` が空、または `WATCH_VISION` がほかの値なら `ValueError`（日本語の文）。
- 送る本文：`{"model", "temperature": 0, "messages": [{"role":"user","content":[{"type":"text","text": PROMPT},{"type":"image_url","image_url":{"url": f"data:{content_type};base64,{b64}"}}]}], "response_format": {"type":"json_schema","json_schema":{"name":"fall_verdict","strict":True,"schema":VERDICT_SCHEMA}}, "provider": {"require_parameters": True}}`。ヘッダは今の `OpenRouterLLM` と同じ（`Authorization: Bearer`）。
- `PROMPT`（日本語）は設計書 §6.4 の考え方で書く：一人暮らしの高齢者の見守り用。床に横たわって動けなさそうな人の見込みを高く、ベッド・ソファで寝ている・床に座っている・ストレッチは低く、迷うときは 0.4〜0.6、`description` は家族に送る日本語 1〜2 文で、場所と姿勢を書く。
- 答えの扱い：`_FENCE` で囲みを外し JSON にして `_matches_schema` で確かめる。`fallen_likelihood` は 0〜1 に収まらなければ失敗、`description` は前後の空白を取って 200 字で切る。失敗はすべて `VisionError`：401/403 →「OpenRouter の API キーが使えません（env.txt の OPENROUTER_API_KEY）」、ほかの HTTP →「画像の判断に失敗しました（HTTP <code>）」、読めない答え →「AI の答えが読めませんでした」、`LLMError`（通信・時間切れ）→ その文のまま。ログには `_redacted_head(resp.text)` だけを出し、送った本文は出さない。

- [ ] **Step 1: 失敗するテストを書く**

`tests/test_llm.py` の `_openrouter`（`post=` に偽の関数を入れて送った本文を受け取る形）にならう。補助 `fake_post(sent, reply=..., status=200)` は、受け取った `body` を `sent["body"]` に入れ、`status_code` と、`choices[0].message.content` が `json.dumps(reply)`（`reply` が文字列ならそのまま）の `.json()`・`.text` を持つ物を返す。

```python
def test_body_has_text_then_image_data_url_and_schema():
    sent = {}
    judge = OpenRouterVision("k", "m", post=fake_post(sent, reply={"person_visible": True, "fallen_likelihood": 0.8, "description": "台所の床に倒れています"}))
    v = judge(b"\xff\xd8abc", "image/jpeg")
    content = sent["body"]["messages"][0]["content"]
    assert [c["type"] for c in content] == ["text", "image_url"]
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8abc").decode()
    assert sent["body"]["response_format"]["json_schema"]["schema"] == VERDICT_SCHEMA
    assert sent["body"]["provider"] == {"require_parameters": True}
    assert v == Verdict(True, 0.8, "台所の床に倒れています")

def test_fenced_json_is_accepted(): ...            # ```json ... ``` で囲まれた答え → Verdict
@pytest.mark.parametrize("reply", [{"person_visible": True}, {"person_visible": True, "fallen_likelihood": 1.5, "description": "x"}, "not json"])
def test_bad_reply_raises_vision_error(reply): ...  # VisionError("AI の答えが読めませんでした")
def test_http_401_names_the_key(): ...             # VisionError の文に "OPENROUTER_API_KEY"
def test_errors_never_log_image_or_key(caplog):
    # 500 を返す偽の post。caplog のどの行にも base64 の文字列も "secret-key" も無い
    ...
def test_fake_vision_by_name(): ...                # fallen_x → 0.9、empty_room → person_visible False、standing → 0.05
def test_make_vision_config():
    assert make_vision({}, lambda: "")[1] == "偽物（画像の名前で判断）"
    with pytest.raises(ValueError): make_vision({"WATCH_VISION": "openrouter"}, lambda: "")
    with pytest.raises(ValueError): make_vision({"WATCH_VISION": "magic"}, lambda: "")
    judge, label = make_vision({"WATCH_VISION": "openrouter", "OPENROUTER_API_KEY": "k"}, lambda: "")
    assert label == "OpenRouter（google/gemini-3-flash-preview）"
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_vision.py`
Expected: FAIL（`ModuleNotFoundError: voice_ltl.vision`）

- [ ] **Step 3: 実装する**

- [ ] **Step 4: 通ることを確かめる。`tests/test_llm.py` も流す（`llm.py` は変えないが、借りる部品の確認）**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_vision.py tests/test_llm.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/vision.py tests/test_vision.py
git commit -m "feat(vision): ask an image model on OpenRouter whether someone has fallen"
```

---

### Task 4: 連絡のモック（`notify.py`）

**Files:**
- Create: `voice_ltl/notify.py`
- Test: `tests/test_notify.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Alert: at: float; description: str; likelihood: float; image: bytes; content_type: str`（`at` は `time.time()` の時刻）
  - `class Notifier(Protocol): def send(self, alert: Alert) -> None: ...`
  - `class MockNotifier`：`__init__(self)`、`sent: list[Alert]`、`send(self, alert) -> None`：`sent` に足し、`logging.getLogger("voice_ltl.notify")` に INFO で `【ここで送信処理】家族へ連絡: <HH:MM:SS> <説明>（見込み 0.xx）` を 1 行出す（時刻は `time.localtime(alert.at)`）。写真は出さない。
- モジュールの docstring に、本物の手段（LINE・メール・Discord）を足すときの約束を書く：`Notifier` を実装する、設定で選ぶ、鍵は `env.txt` に書き、`llm.py` の CLI に渡さない環境変数の一覧にも足す。

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_mock_notifier_logs_one_line_without_image(caplog, monkeypatch):
    monkeypatch.setattr(notify.time, "localtime", lambda t: time.struct_time((2026, 12, 2, 12, 3, 45, 2, 336, 0)))
    n = notify.MockNotifier()
    a = notify.Alert(0.0, "台所の床に倒れています", 0.82, b"\xff\xd8IMAGEDATA", "image/jpeg")
    with caplog.at_level(logging.INFO, logger="voice_ltl.notify"):
        n.send(a)
    assert n.sent == [a]
    assert [r.getMessage() for r in caplog.records] == ["【ここで送信処理】家族へ連絡: 12:03:45 台所の床に倒れています（見込み 0.82）"]
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_notify.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 実装する**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_notify.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/notify.py tests/test_notify.py
git commit -m "feat(notify): mock family notifier that only logs where sending would happen"
```

---

### Task 5: 見守りの状態と進め方（`watch.py`）

**Files:**
- Create: `voice_ltl/watch.py`
- Test: `tests/test_watch.py`

**Interfaces:**
- Consumes: Task 1 の `Session.status/generation/submit_formula/add_stop_listener` と `BUSY`、Task 3 の `Verdict`・`VisionError`・`Judge`、Task 4 の `Alert`・`Notifier`。カメラは `latest() -> tuple[float, str, bytes] | None`（`time.monotonic()` の時刻）を持つものなら何でもよい。
- Produces:
  - `@dataclass(frozen=True) class WatchConfig: interval_s=60.0; confirm_s=30.0; suspect=0.4; min_confidence=0.6; shots=4; settle_s=0.5; frame_timeout_s=3.0; turn_timeout_s=60.0`
  - `watch_config(env: Mapping[str, str]) -> WatchConfig`：`WATCH_INTERVAL_S`・`WATCH_CONFIRM_S`・`WATCH_SUSPECT`・`WATCH_MIN_CONFIDENCE`。空は既定。秒は 0 より大きい有限の数、見込みは 0〜1、でなければ `ValueError`（日本語、変数名と今の値を含める）。
  - `TURN_FORMULA = "F turned_left"`、`TURN_LABEL = "（見守り）左に回る"`
  - `class Watch`：
    - `__init__(self, session, camera, judge: Judge, notifier: Notifier, config: WatchConfig, vision_label: str, refuse_start: str | None = None, wall: Callable[[], float] = time.time)`
    - `start(self, now: float) -> str | None`：`refuse_start` があればそれを返して何もしない。そうでなければ「待っている」にし、最初の見回しを `now`（すぐ）にして `None`。
    - `stop(self) -> None`：「止まっている」へ（Go2 には何も送らない。動いている旋回は Session の側で終わる）。
    - `scan_now(self, now: float) -> None`：「待っている」のときだけ、次の見回しを `now` にする。
    - `acknowledge(self, now: float) -> None`：「知らせた」のときだけ「待っている」へ、次の見回しは `now + interval_s`。
    - `on_session_stop(self) -> None`：**ロックを取らずに** `threading.Event` を立てるだけ。次の `step` の最初に見て「止まっている」にする。
    - `step(self, now: float) -> None`：下の表のとおりに 1 回ぶん進める。止めの Event を最初に見る。
    - `snapshot(self, now: float) -> dict`：`{"state", "next_scan_in"（待っているときの残り秒。ほかは None）, "message", "vision", "shots": [{"id", "label"（"1/4"〜"4/4"・"確かめ"）, "at"（wall 時刻）, "person_visible", "fallen_likelihood", "description", "error"}], "alerts": [{"at", "description", "likelihood", "shot_id"}], "camera": {"names": [...], "current": "..."} か None}`。`camera` は、カメラが `names()` と `current()` を持つときだけ。
    - `shot_image(self, shot_id: int) -> tuple[str, bytes] | None`
  - `watch_loop(watch: Watch, stop: threading.Event, period: float = 0.2) -> None`：`stop` が立つまで `watch.step(time.monotonic())`。例外はログに出し、`watch.stop()` してから続ける。
- 状態の名前（`snapshot()["state"]`）：`"off"`・`"waiting"`・`"scanning"`・`"confirming"`・`"alerted"`。初めは `"off"`。
- `step` の進め方（ロックは Watch 自身の `threading.Lock`。Session を呼ぶ間も持ってよい。Session 側からは `on_session_stop` しか呼ばれないので、デッドロックしない）：

| 状態・段階 | step でやること |
|---|---|
| waiting | `now >= next_scan` かつ `session.status() not in BUSY` なら、写真を撮る段階へ（`since = now`、1 枚目）。忙しければ待ち続ける |
| 撮る段階（見回し・確かめ共通） | `camera.latest()` の時刻が `since + settle_s` 以上なら、その 1 枚を `judge` に渡す。1 枚目（旋回の前）は `since` 以上でよい。`now > since + settle_s + frame_timeout_s` まで来なければ失敗「カメラから写真が来ません」 |
| 判断のあと（見回し） | 見込み `>= suspect` なら confirming（`confirm_at = now + confirm_s`）。それ以外で 4 枚目なら waiting（`next_scan = now + interval_s`）。それ以外は旋回へ |
| 旋回 | `session.status() in BUSY` なら見回しをやめ waiting（`message`「声の指示を優先しました」）。そうでなければ `gen = submit_formula(TURN_FORMULA, TURN_LABEL)`（`None` も同じくやめる） |
| 旋回の完了待ち | `generation() != gen` → やめる（「声の指示を優先しました」）。`status() == "done"` → 次の 1 枚を撮る段階（`since = now`）。`"error"` → 失敗「旋回できませんでした」。`turn_timeout_s` を過ぎたら失敗「旋回が終わりません」 |
| confirming | `now >= confirm_at` で撮る段階（`since = now`。Session の状態は見ない）。判断で見込み `>= min_confidence` なら `notifier.send(Alert(...))` して alerted。そうでなければ waiting |
| alerted | 何もしない |
| 失敗（どの段階でも） | `message` に理由を入れ waiting（`next_scan = now + interval_s`）。`VisionError` は、その文を `message` に入れる。連絡はしない |

- 見回しの写真は、見回しを始めるたびに作り直す（最後の一周 ＋ 確かめの 1 枚だけを持つ）。連絡の写真は `alerts` から `shot_id` で引けるよう、連絡に使った写真は消さない。
- 「待っている」に戻るたびに、次の見回しは戻った時刻 `+ interval_s`（一周の終わりから数える）。

- [ ] **Step 1: 失敗するテストを書く**

偽物で組む：`FakeDriver`（`status()` の返り値を外から決められ、`submit_formula` を記録して増える `gen` を返し、`finish(status)` で `"done"`/`"error"` にできる）、`FrameCamera`（`latest()` が持たせた `(t, ctype, data)` を返す）、`ScriptedJudge`（見込みの列を順に返す。`VisionError` も入れられる）、`MockNotifier`。時刻は数で渡す。

```python
def test_four_shots_three_turns_then_wait(): ...
    # start(0) → 4 枚撮る。submit_formula は 3 回。最後は waiting、next_scan_in == 60
def test_suspect_then_confirm_sends_one_alert(): ...
    # 3 枚目 0.5 → 旋回せず confirming。30 秒後の写真が 0.7 → alerted、notifier.sent が 1 件
    # その後 step を何度回しても sent は 1 件。acknowledge → waiting
def test_below_suspect_is_ignored():   # 0.39 では confirming にならない
def test_confirm_below_min_confidence_returns_to_waiting():   # 0.59 → waiting、連絡なし
def test_does_not_turn_while_transcribing(): ...
    # 1 枚目のあと status を "transcribing" に → submit_formula を呼ばず waiting、message「声の指示を優先しました」
def test_waits_for_idle_before_scanning():   # 時刻が来ても status が "executing" の間は撮らない
def test_other_instruction_aborts_scan():   # 旋回中に generation が変わる → waiting
def test_turn_error_and_timeout_are_failures():   # "error" → 「旋回できませんでした」、60 秒 → 「旋回が終わりません」
def test_stale_frame_is_never_judged(): ...
    # 旋回が終わった時刻より前の写真しか無い → judge は呼ばれない。3.5 秒後に「カメラから写真が来ません」
def test_vision_error_is_shown_not_silent():   # VisionError("AI の答えが読めませんでした") → message に入り、連絡なし、waiting
@pytest.mark.parametrize("state", ["waiting", "scanning", "confirming", "alerted"])
def test_session_stop_halts_from_every_state(state): ...
    # on_session_stop() → 次の step で off。以後 submit_formula も send も起きない。alerts は残る
def test_refuse_start_reason_is_returned():   # refuse_start="実機では…" → start が文を返し、off のまま
def test_watch_config_from_env(): ...          # 既定値、"WATCH_SUSPECT": "1.5" や "WATCH_INTERVAL_S": "0" で ValueError

def test_end_to_end_with_fake_go2_still_camera_and_fake_vision(tmp_path):
    # 本物の Session（DirectSimLink(SimGo2())、background=False、FakeLLM([])）、StillCamera(placeholder_images(), "fallen_person")、
    # FakeVision(cam.current)、MockNotifier、WatchConfig(confirm_s=1.0)。
    # link.advance / session.tick と watch.step を同じ時刻の列で回す（camera の時刻は monkeypatch で同じ時計に）
    # → 連絡が 1 件。cam を "standing_person" にして同じことをすると 0 件
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_watch.py`
Expected: FAIL（`ModuleNotFoundError: voice_ltl.watch`）

- [ ] **Step 3: 実装する**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_watch.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/watch.py tests/test_watch.py
git commit -m "feat(watch): look around, confirm a fall after a wait, then notify once"
```

---

### Task 6: サーバーにつなぐ（API・見守りの画面・起動）

**Files:**
- Modify: `voice_ltl/server.py`（docstring の一覧、`create_app`、`_serve`）
- Create: `voice_ltl/static/watch.html`、`voice_ltl/static/watch.js`
- Modify: `voice_ltl/static/index.html`（ヘッダ `<header class="topbar">` の中に「見守り」へのリンクを 1 つ。`href="/watch"`）
- Test: `tests/test_server_watch.py`

**Interfaces:**
- Consumes: Task 2 の `StillCamera`・`placeholder_images`・`load_still_images`、Task 3 の `make_vision`、Task 4 の `MockNotifier`、Task 5 の `Watch`・`watch_config`・`watch_loop`。
- Produces:
  - `create_app(session, sim, page_port=UI_PORT, watch: "Watch | None" = None) -> FastAPI`。`watch` が `None` なら、今までと全く同じ（`/watch` も 404）。
  - `watch` があるとき足す（すべて `LocalOnly` を通る。Watch に渡す `now` は `time.monotonic()`）：
    - `GET /watch` → `static/watch.html`（`Cache-Control: no-store`）
    - `POST /api/watch/start` → 204。`start()` が文を返したら 409、`detail` にその文
    - `POST /api/watch/stop`・`/api/watch/now`・`/api/watch/ack` → 204
    - `GET /api/watch/shot/{shot_id}` → 画像（その Content-Type、`no-store`）。無ければ 404
    - `POST /api/watch/camera`（`{"name": str}`）→ 204。カメラが `select` を持たなければ 404、無い名前は 400
    - `WS /ws/watch` → 0.5 秒ごとに `watch.snapshot(time.monotonic())` に `"session_status": session.status()` を足して送る
  - `_serve` で（ROS を読み込んだ後、`control_loop` を始める前に）：
    - カメラ：`kind == "fake"` → `StillCamera({**placeholder_images(), **load_still_images(REPO / "watch_samples")}, "fallen_person")`、`"gazebo"` → `SimCamera(link.node)`、`"robot"` → `VideoHubCamera()`。
    - AI：`make_vision(os.environ, name_of)`（`name_of` は StillCamera なら `cam.current`、ほかは `lambda: ""`）。`ValueError` は `_logger.error` して `SystemExit(1)`（今の設定の誤りと同じ扱い）。
    - `refuse_start`：`kind == "robot"` で `WATCH_VISION` が fake のとき「実機では偽の AI は使えません（env.txt の WATCH_VISION=openrouter）」。
    - `Watch(session, cam, judge, MockNotifier(), watch_config(os.environ), label, refuse_start)`、`session.add_stop_listener(watch.on_session_stop)`、`watch_loop` を daemon スレッドで起動（`control_loop` と同じ `stop` Event）。終わるときにカメラを `close()`。
    - 起動時のログに `見守り: http://localhost:<port>/watch（AI: <label>）` を 1 行。
- 画面（`watch.html`・`watch.js`）は設計書 §6.7 の図の要素をそろえる：状態と次の見回しまでの秒数、ボタン（見守りを始める／止める・今すぐ見回す・確認した）、最後の見回しの写真（`/api/watch/shot/<id>`）と見込み・説明・失敗、連絡（モック）の一覧、偽のカメラの画像の選択（`camera` が `null` でないときだけ）、AI のラベル、`message`。409 の `detail` は画面に出す。見た目は `style.css` を読み込んで今のページに合わせる。

- [ ] **Step 1: 失敗するテストを書く**

`tests/test_server.py` の `make_client` と同じ形（`TestClient(..., base_url=PAGE, headers={"origin": PAGE})`）。Watch は本物を、Session は `FakeLLM([])` と `DirectSimLink(SimGo2())`、カメラは `StillCamera(placeholder_images(), "fallen_person")`、AI は `FakeVision`、連絡は `MockNotifier` で組む。

```python
def test_without_watch_nothing_changes(tmp_path):   # create_app(sess, None, 8810) で GET /watch が 404
def test_watch_page_served(tmp_path):               # GET /watch が 200、text/html
def test_start_stop_now_ack(tmp_path): ...          # 各 POST が 204、start のあと snapshot の state が "waiting"
def test_start_refused_returns_409_with_reason(tmp_path):   # refuse_start="実機では偽の AI は使えません…" → 409、detail にその文
def test_camera_select(tmp_path): ...               # "standing_person" → 204、"zzz" → 400。select の無いカメラなら 404
def test_shot_image_and_missing(tmp_path): ...      # watch.step で 1 枚撮らせてから GET → 200 と image/png。無い id は 404
def test_ws_watch_sends_snapshot(tmp_path): ...     # /ws/watch の 1 通目に "state" と "session_status"
def test_watch_api_needs_page_origin(tmp_path):     # Origin 無しの POST /api/watch/start は 403
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_server_watch.py`
Expected: FAIL

- [ ] **Step 3: `create_app` と `_serve` を実装し、画面を作る**

- [ ] **Step 4: 通ることを確かめる。既存のサーバーのテストも流す**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_server_watch.py tests/test_server.py`
Expected: PASS

- [ ] **Step 5: 偽の Go2 で画面を動かして確かめる**

Run: `docker compose --profile fake up -d` → <http://localhost:8810/watch> を開く。「見守りを始める」→ 偽のカメラが「fallen_person」のまま約 30 秒（確かめ）後に「連絡（モック）」が 1 件出ること、ログに `【ここで送信処理】` が 1 行出ること（`docker compose logs app`）。「standing_person」にして「確認した」→「今すぐ見回す」で連絡が増えないこと。声の操作のページの「止める」で見守りが「止まっている」になること。確かめたら `docker compose --profile fake down`。

- [ ] **Step 6: Commit**

```bash
git add voice_ltl/server.py voice_ltl/static/watch.html voice_ltl/static/watch.js voice_ltl/static/index.html tests/test_server_watch.py
git commit -m "feat(server): watch page and API, wired to the camera, the vision model and the mock notifier"
```

---

### Task 7: 写真を本物の AI で確かめる道具・設定の例・README

**Files:**
- Create: `voice_ltl/watch_check.py`
- Modify: `env.txt.example`（見守りの 5 つの設定を、説明と既定値つきで足す）
- Modify: `README.md`（目次と「見守り（倒れた人に気づいて家族に知らせる）」の節）
- Test: `tests/test_watch_check.py`

**Interfaces:**
- Consumes: Task 3 の `OpenRouterVision`・`VisionError`、Task 2 の画像の Content-Type の決め方（拡張子から）。
- Produces: `main(argv: list[str] | None = None, judge: Judge | None = None) -> int`。`python3 -m voice_ltl.watch_check <画像>...`。`judge` が `None` なら環境変数から `OpenRouterVision`（`OPENROUTER_API_KEY` が空なら「env.txt の OPENROUTER_API_KEY が空です」を出して 1）。1 枚ごとに `<ファイル名>\t人: あり|なし\t見込み 0.xx\t<説明>` を 1 行、失敗は `<ファイル名>\t失敗: <文>`。1 枚でも失敗すれば終了コード 1、なければ 0。画像でない拡張子は失敗として扱う。
- README の節に書くこと：Windows（PowerShell）と Mac・Linux の起動の仕方（`docker compose --profile fake up` → `/watch`）、偽のカメラと `watch_samples/`（自分の写真を置く。git に入らない。人の写真をリポジトリに入れない）、`WATCH_VISION=openrouter` に切り替える方法と費用の目安（既定で約 35 円/時）、**家の中の写真を OpenRouter（とその先の AI の会社）に送ること**、`watch_check` の使い方、実機（班の PC）で確かめる手順（`compose.robot.yaml` で起動 → `/watch` で写真が出るか → 「今すぐ見回す」で一周するか。安全の約束は `docs/real_robot.md` のとおり）、連絡は今はモックであること。

- [ ] **Step 1: 失敗するテストを書く**

```python
def test_prints_one_line_per_image(tmp_path, capsys):
    (tmp_path / "fallen_a.jpg").write_bytes(b"\xff\xd8x"); (tmp_path / "b.png").write_bytes(b"\x89PNGx")
    judge = lambda img, ct: Verdict(True, 0.82, "床に倒れています") if ct == "image/jpeg" else Verdict(False, 0.0, "人はいません")
    assert watch_check.main([str(tmp_path / "fallen_a.jpg"), str(tmp_path / "b.png")], judge=judge) == 0
    assert capsys.readouterr().out.splitlines() == ["fallen_a.jpg\t人: あり\t見込み 0.82\t床に倒れています", "b.png\t人: なし\t見込み 0.00\t人はいません"]

def test_failure_sets_exit_code(tmp_path, capsys): ...   # judge が VisionError → 「失敗: …」の行と終了コード 1
def test_missing_key_without_judge(monkeypatch, capsys): ...   # OPENROUTER_API_KEY 無し → 1
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_watch_check.py`
Expected: FAIL

- [ ] **Step 3: 実装し、`env.txt.example` と README を書く**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_watch_check.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/watch_check.py tests/test_watch_check.py env.txt.example README.md
git commit -m "feat(watch): photo check tool, settings example and README section"
```

---

## 最後に（全部のタスクのあと）

- 足したテストのファイルをまとめて流す：`docker compose run --rm --no-deps app python3 -m pytest -q tests/test_session_formula.py tests/test_camera.py tests/test_vision.py tests/test_notify.py tests/test_watch.py tests/test_server_watch.py tests/test_watch_check.py tests/test_session.py tests/test_server.py tests/test_llm.py`
- 全部のテスト（`-m "not slow" tests nl_control/tests`）は、利用者に確かめてから流す。
- GitHub へ push して PR を出すのは、利用者に確かめてから。
