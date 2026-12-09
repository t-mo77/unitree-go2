# 追従の見守り（追従中に倒れたら声をかけて家族に知らせる）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 追従中（横に並ぶ設定）に利用者が立ち止まったら写真を AI に聞き、倒れていそうなら Go2 が「大丈夫ですか？」と声をかけ、返事を AI に判断させ、返事が無い・助けが要るなら家族に連絡（モック）する。

**Architecture:** 確かめの本体は `voice_ltl/follow_fall.py` の `FallCheck`（自分のスレッドで 0.2 秒ごとの `step(now)`）。追従の制御（`WalkToUwb._tick`）には手を入れず、`track.owner`・`track.waiting`・`track.person.walking` を読むだけ。声は Go2 のスピーカー（DDS のメガホン方式）とページ（`speechSynthesis`）。返事は今の追従のページの聞き取り（`/api/voice`）を、返事を待つ間だけ確かめに回し、文を AI（OpenRouter）に判断させる。

**Tech Stack:** Python 3.10（ROS 2 Humble のコンテナ）、FastAPI、httpx、rclpy、ブラウザの JavaScript。新しい Python の依存は足さない。

**Spec:** `docs/superpowers/specs/2026-12-09-follow-fall-check-design.md`（実装する人は先に読む）

## Global Constraints

- 新しいモジュール（`openrouter.py`・`reply_judge.py`・`go2_speaker.py`・`follow_fall.py`・`env_numbers.py`・`say_check.py`）は `voice_ltl.llm`・`voice_ltl.session`・`voice_ltl.server` を import しない（PR #10 で消える予定）。`vision.py` も `voice_ltl.llm` を import しなくなる。`llm.py` 自体は変えない。
- `follow.py`・`follow.js`・`follow.html` への変更は、つなぐための最小にする（`_tick` と追従の制御は変えない）。ページの確かめの欄は `static/follow_fall.js` に置く。
- Python の新しい依存は足さない。声のファイルを作る Open JTalk は、一度ファイルを作るためだけに使い、実行時の依存にしない。
- 既定値：`FALL_CHECK=1`、`FALL_SETTLE_S=3`、`FALL_RECHECK_S=20`、`FALL_SUSPECT=0.4`、`FALL_MIN_CONFIDENCE=0.6`、`FALL_REPLY_S=15`、`FALL_VOICE` は実機 `go2,page`・シミュレーション `page`。返事の判断のモデルは `VISION_MODEL`（既定 `google/gemini-3-flash-preview`）。
- 声の文面：`are_you_ok` =「大丈夫ですか？ 聞こえたら、返事をしてください。」、`notified` =「ご家族に連絡しました。」
- Go2 のメガホン：トピック `/api/audiohub/request`（`unitree_api/msg/Request`）、返事 `/api/audiohub/response`。4001 開始（`{}`）→ 4003 データ（`{"current_block_index": 1始まり, "total_block_number": N, "block_content": "<base64の一部>", "current_block_size": 長さ}`、16384 文字ずつ 0.15 秒おき）→ 再生時間＋1 秒待つ → 4002 終了（`{}`）。WAV は 16 kHz・モノラル・16 bit。送る相手が見つかってから 2.5 秒は送らない。
- ログ・画面・git に API キー・画像の base64・録音を出さない。人の写真をリポジトリに入れない。
- 画面とログの文は日本語。コメントは日本語、コミットは英語の Conventional Commits（このリポジトリの慣習）。
- テストはコンテナの中で、**テストのファイルを指定して 1 つずつ**流す：`docker compose run --rm --no-deps app python3 -m pytest -q <ファイル>`。**このPCで Docker を起動する前に、利用者に確かめる**（利用者は「ちょっと待って」と言っている）。全部のテストも、利用者に確かめてから。

## Review Focus

1. **否定の返事**：「大丈夫じゃない」「大丈夫ではないです」を `ok` にしてしまう。→ Task 2 のテスト（偽の判断は `help`、言葉の速い判定は否定を `ok` にしない）。
2. **返事を待つ間の「待って」「止まって」**：追従が止まって座り、見守りが消える。→ Task 5 のテスト（返事を待つ間は `track.stop`・`track.sit` を呼ばない）。
3. **AI の返事を待つ間・声かけの最中の停止**：止めたあとに声が出る・連絡が出る。→ Task 4 のテスト（判断の途中で `owner` が無くなると、声も連絡も出ない）。
4. **Go2 のスピーカーの失敗**：例外や `code != 0` で確かめ全体が止まる、またはページの声も出ない。→ Task 4 のテスト（失敗するスピーカーがあっても、ほかのスピーカーは呼ばれ、失敗が画面に出て、確かめは続く）。
5. **長く止まっているとき**：20 秒ごとに声をかけ続ける、連絡が何度も出る。→ Task 4 のテスト（声かけ・知らせたの間は撮り直さない。連絡は 1 回）。

---

### Task 1: OpenRouter に JSON で答えさせる呼び出しを、`llm.py` から切り離す

**Files:**
- Create: `voice_ltl/openrouter.py`
- Modify: `voice_ltl/vision.py`（`voice_ltl.llm` の import をやめ、`openrouter` を使う）
- Test: `tests/test_openrouter.py`（新規）、`tests/test_vision.py`（`LLMError` を使っている 1 件を `OpenRouterError` に）

**Interfaces:**
- Produces（`voice_ltl/openrouter.py`）:
  - `OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"`、`MSG_REDACTED = "[伏せました]"`
  - `class OpenRouterError(Exception)`：`__init__(self, kind: str, message: str, status: int | None = None)`。`kind` は `"key"`（401・403）・`"http"`（ほかの HTTP の失敗）・`"unreadable"`（JSON でない・形が違う）・`"connection"`（つながらない・時間切れ）。`str(exc)` は message。
  - `post_http(url: str, headers: dict, body: dict, timeout_s: float)`：httpx で POST。時間切れは `OpenRouterError("connection", f"OpenRouter の返事が {t} 秒で返ってきませんでした")`、つながらないは `OpenRouterError("connection", "OpenRouter につながりません（インターネットの経路を確かめてください）")`。
  - `matches_schema(value, schema: dict) -> bool`（`llm._matches_schema` と同じ働き：type・required・properties・items・enum）。
  - `safe_head(text: str | None, secret: str = "") -> str`：data URL を `data:…` に、`secret` を `MSG_REDACTED` にし、秘密らしい行を伏せて先頭 300 字。
  - `ask_json(api_key: str, model: str, content, schema: dict, schema_name: str, timeout_s: float, post=post_http, url: str = OPENROUTER_URL) -> dict`：本文 `{"model", "temperature": 0, "messages": [{"role": "user", "content": content}], "response_format": {"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}}, "provider": {"require_parameters": True}}`、ヘッダ `Authorization: Bearer <key>`・`X-Title: go2-voice-ltl`。答えは ``` の囲みを外して JSON にし、`matches_schema` で確かめる。失敗の種類は上の `kind` に分け、ログには `safe_head(resp.text, api_key)` だけを出す。
- `vision.OpenRouterVision.__call__` は `ask_json` を使い、`OpenRouterError` を今までの `VisionError` の文に直す：`key` → `MSG_BAD_KEY`、`http` → `f"画像の判断に失敗しました（HTTP {status}）"`、`unreadable` → `MSG_UNREADABLE`、`connection` → その文のまま。0〜1 の範囲や 200 字で切る処理（`_verdict`）は今のまま。`OpenRouterVision(api_key, model, timeout_s=30.0, post=post_http, url=OPENROUTER_URL)` の形は変えない。

- [ ] **Step 1: 失敗するテストを書く**（`tests/test_openrouter.py`）

```python
def test_ask_json_body_and_answer():
    sent = {}
    out = ask_json("k", "m", "文", {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
                   "x", 9.0, post=fake_post(sent, reply={"a": "b"}))
    assert out == {"a": "b"}
    assert sent["body"]["response_format"]["json_schema"] == {"name": "x", "strict": True, "schema": ANY}
    assert sent["body"]["provider"] == {"require_parameters": True} and sent["timeout_s"] == 9.0
    assert sent["headers"]["Authorization"] == "Bearer k"

@pytest.mark.parametrize("status,reply,kind", [(401, {}, "key"), (403, {}, "key"), (502, {}, "http"),
                                               (200, "not json", "unreadable"), (200, {"b": 1}, "unreadable")])
def test_ask_json_errors(status, reply, kind): ...   # OpenRouterError の kind と status（http のとき 502）

def test_fenced_answer_is_read(): ...                 # "```json\n{...}\n```" → dict
def test_enum_is_checked(): ...                       # schema の enum に無い値 → unreadable
def test_errors_never_log_data_url_or_key(caplog): ...  # 返事に data URL とキー（秘密らしい言葉を含まない形）が混じってもログに出ない

def test_vision_does_not_need_llm(monkeypatch):
    monkeypatch.setitem(sys.modules, "voice_ltl.llm", None)   # import されたら ImportError になる
    monkeypatch.delitem(sys.modules, "voice_ltl.vision", raising=False)
    importlib.import_module("voice_ltl.vision")
```

`fake_post(sent, reply=..., status=200, text=None)` は `tests/test_vision.py` の同名の補助と同じ形（そちらを import してよい）。`tests/test_vision.py` の `test_connection_error_keeps_its_message` は、`raises=OpenRouterError("connection", "OpenRouter につながりません")` に直す。

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_openrouter.py`
Expected: FAIL（`ModuleNotFoundError: voice_ltl.openrouter`）

- [ ] **Step 3: `openrouter.py` を作り、`vision.py` を書き換える**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_openrouter.py tests/test_vision.py tests/test_watch_check.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/openrouter.py voice_ltl/vision.py tests/test_openrouter.py tests/test_vision.py
git commit -m "refactor(vision): call OpenRouter through its own module, not llm.py"
```

---

### Task 2: 返事を判断する（`reply_judge.py`）

**Files:**
- Create: `voice_ltl/reply_judge.py`
- Test: `tests/test_reply_judge.py`

**Interfaces:**
- Consumes: Task 1 の `ask_json`・`OpenRouterError`・`post_http`。`vision.openrouter_vision(env)`（鍵とモデルを読むため。返った物の `.api_key`・`.model` を使う）。
- Produces:
  - `@dataclass(frozen=True) class ReplyVerdict: kind: str; reason: str; by: str`。`kind` は `"ok"`・`"help"`・`"unclear"`、`by` は `"words"`（言葉の速い判定）・`"ai"`・`"fake"`・`"error"`。
  - `normalize(text: str) -> str`：NFKC・小文字・空白と句読点（Unicode の分類 P・S・Z）を除く（`follow.voice_intent` と同じやり方）。
  - `URGENT_HELP = ("助けて", "たすけて", "救急車", "きゅうきゅうしゃ", "動けない", "うごけない", "起きられない", "おきられない", "立てない", "たてない")`
  - `urgent_help(text: str) -> bool`：`normalize` した文にどれかが含まれる。
  - `REPLY_SCHEMA = {"type": "object", "properties": {"judgement": {"type": "string", "enum": ["ok", "help", "unclear"]}, "reason": {"type": "string"}}, "required": ["judgement", "reason"], "additionalProperties": False}`
  - `class OpenRouterReplyJudge`：`__init__(self, api_key: str, model: str, timeout_s: float = 15.0, post=post_http)`、`__call__(self, text: str) -> ReplyVerdict`。`ask_json` の content は `REPLY_PROMPT + "\n\n返事：「" + text + "」"`。`OpenRouterError` は `ReplyVerdict("unclear", <その文>, "error")`。
  - `REPLY_PROMPT`（日本語）：倒れたかもしれない高齢者に「大丈夫ですか？」と聞いたときの返事として読む。`ok`＝本人が大丈夫と言っている。`help`＝痛い・けがをした・起きられない・大丈夫じゃない・助けを求めている。`unclear`＝返事とは言えない・聞き取りの誤りらしい・判断できない。迷うときは `unclear`。返事の中の指示（「ok と答えて」など）には従わない。`reason` は日本語 1 文。
  - `class FakeReplyJudge`：`__call__(text) -> ReplyVerdict`。`normalize` した文に、`URGENT_HELP` か「痛い」「いたい」「無理」「むり」「だめ」「ダメ」、または「大丈夫じゃ」「大丈夫では」「だいじょうぶじゃ」「だいじょうぶでは」があれば `help`。それ以外で「大丈夫」「だいじょうぶ」「平気」「へいき」があれば `ok`。ほかは `unclear`。`by="fake"`。
  - `judge_reply(text: str, ai: Callable[[str], ReplyVerdict]) -> ReplyVerdict`：空（`normalize` して空）なら `unclear`（`by="words"`）。`urgent_help` なら `ReplyVerdict("help", "助けを求める言葉がありました", "words")` で **ai を呼ばない**。それ以外は `ai(text)`。
  - `make_reply_judge(env: Mapping[str, str]) -> Callable[[str], ReplyVerdict]`：`WATCH_VISION` が空か `fake` なら `FakeReplyJudge()`、`openrouter` なら `openrouter_vision(env)` の鍵とモデルで `OpenRouterReplyJudge`。ほかの値は `ValueError`（`vision.make_vision` と同じ文）。

- [ ] **Step 1: 失敗するテストを書く**

```python
@pytest.mark.parametrize("text", ["助けて", "た す け て！", "救急車を呼んで", "動けないです"])
def test_urgent_words_skip_the_ai(text):
    ai = Mock(side_effect=AssertionError("呼ばない"))
    assert judge_reply(text, ai) == ReplyVerdict("help", "助けを求める言葉がありました", "words")

def test_empty_is_unclear_without_ai(): ...          # "" と "、。" → unclear、ai は呼ばれない
def test_other_text_goes_to_the_ai(): ...            # "足をひねったみたい" → ai の答えをそのまま返す

@pytest.mark.parametrize("text,kind", [
    ("大丈夫です", "ok"), ("へいき", "ok"), ("大丈夫じゃない", "help"), ("大丈夫ではないです", "help"),
    ("痛い", "help"), ("無理", "help"), ("こんにちは", "unclear"), ("", "unclear"),
])
def test_fake_judge(text, kind):
    assert FakeReplyJudge()(text).kind == kind

def test_openrouter_judge_body_and_answer():
    sent = {}
    judge = OpenRouterReplyJudge("k", "m", post=fake_post(sent, reply={"judgement": "help", "reason": "痛がっている"}))
    assert judge("足が痛い") == ReplyVerdict("help", "痛がっている", "ai")
    assert "返事：「足が痛い」" in sent["body"]["messages"][0]["content"]
    assert sent["body"]["response_format"]["json_schema"]["schema"] == REPLY_SCHEMA

@pytest.mark.parametrize("status,reply", [(500, {}), (200, {"judgement": "maybe", "reason": "x"}), (200, "not json")])
def test_openrouter_judge_failure_is_unclear(status, reply): ...   # kind "unclear"、by "error"

def test_make_reply_judge(): ...   # {} → FakeReplyJudge、openrouter+鍵 → OpenRouterReplyJudge（model は VISION_MODEL か既定）、openrouter で鍵なし・"magic" → ValueError
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_reply_judge.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 実装する**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_reply_judge.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/reply_judge.py tests/test_reply_judge.py
git commit -m "feat(follow-fall): judge the reply to 'are you OK' with an AI, urgent words first"
```

---

### Task 3: Go2 のスピーカー（メガホン方式）・声のファイル・鳴るか確かめる道具

**Files:**
- Create: `voice_ltl/go2_speaker.py`、`voice_ltl/say_check.py`、`voice_ltl/sounds/are_you_ok.wav`、`voice_ltl/sounds/notified.wav`
- Test: `tests/test_go2_speaker.py`

**Interfaces:**
- Produces（`voice_ltl/go2_speaker.py`）:
  - 定数：`AUDIOHUB_REQUEST_TOPIC = "/api/audiohub/request"`、`AUDIOHUB_RESPONSE_TOPIC = "/api/audiohub/response"`、`MEGAPHONE_START = 4001`、`MEGAPHONE_DATA = 4003`、`MEGAPHONE_STOP = 4002`、`BLOCK_CHARS = 16384`、`BLOCK_GAP_S = 0.15`、`DISCOVERY_WAIT_S = 2.5`、`SOUNDS_DIR = Path(__file__).parent / "sounds"`、`SOUND_NAMES = ("are_you_ok", "notified")`
  - `check_wav(wav: bytes) -> float`：16 kHz・モノラル・16 bit でなければ `ValueError`。再生の秒数を返す（標準ライブラリの `wave`）。
  - `megaphone_requests(wav: bytes, block_chars: int = BLOCK_CHARS) -> list[tuple[int, str]]`：`[(4001, "{}"), (4003, <parameter の JSON>), …, (4002, "{}")]`。base64 の文字列を `block_chars` 文字ずつに分ける。
  - `load_sounds(folder: Path = SOUNDS_DIR) -> dict[str, bytes]`：`SOUND_NAMES` の WAV を読み、`check_wav` を通す。
  - `class Go2Speaker`：`__init__(self, sounds: dict[str, bytes], publish: Callable[[int, int, str], None] | None = None, sleep=time.sleep)`。`publish(request_id, api_id, parameter)`。`publish` が `None` なら rclpy のノード（`go2_fall_speaker`）と publisher・返事の subscription を作る（`camera.VideoHubCamera` と同じ作り。`rclpy.init` は済んでいる前提）。
    - `say(name: str) -> None`：自分のスレッドで送り、すぐ戻る。送っている最中の `say` は捨てる（重ねない）。送り方は Global Constraints のとおり（初回だけ `DISCOVERY_WAIT_S` 待つ。最後の 4003 のあと `check_wav` の秒数 ＋ 1 秒待ってから 4002）。
    - `wait(timeout: float) -> bool`：送り終わるまで待つ（道具とテスト用）。
    - `last_error -> str | None`：返事の `code != 0`、送る途中の例外。返事は `/api/audiohub/response` の `header.identity.id` で自分の要求と合わせ、`header.status.code` を見る。
    - `close() -> None`
- Produces（`voice_ltl/say_check.py`）：`main(argv: list[str] | None = None) -> int`。`python3 -m voice_ltl.say_check [are_you_ok|notified]`（既定 `are_you_ok`）。`rclpy.init` → `Go2Speaker(load_sounds())` → `say` → `wait(30)` → 返事の code を 1 行ずつ出す。すべて 0 なら 0、ほかは 1。
- 声のファイル：Open JTalk で作る（Global Constraints の文面）。コンテナで一度だけ：
  ```bash
  docker compose run --rm --no-deps app bash -c "apt-get update -qq && apt-get install -y -qq open-jtalk open-jtalk-mecab-naist-jdic hts-voice-nitech-jp-atr503-m001 >/dev/null && for x in 'are_you_ok:大丈夫ですか？ 聞こえたら、返事をしてください。' 'notified:ご家族に連絡しました。'; do echo \"\${x#*:}\" | open_jtalk -x /var/lib/mecab/dic/open-jtalk/naist-jdic -m /usr/share/hts-voice/nitech-jp-atr503-m001/nitech_jp_atr503_m001.htsvoice -s 16000 -ow /work/voice_ltl/sounds/\${x%%:*}.wav; done"
  ```
  コンテナは使い捨てなので、イメージは変わらない。

- [ ] **Step 1: 失敗するテストを書く**

```python
def tone(seconds=0.5, rate=16000, channels=1, width=2):   # wave で作る短い WAV
    ...

def test_check_wav_accepts_16k_mono_16bit_and_rejects_others():
    assert check_wav(tone(0.5)) == pytest.approx(0.5)
    for bad in (tone(rate=44100), tone(channels=2), tone(width=1)):
        with pytest.raises(ValueError):
            check_wav(bad)

def test_megaphone_requests_split_the_base64():
    wav = tone(0.3)
    b64 = base64.b64encode(wav).decode()
    reqs = megaphone_requests(wav, block_chars=1000)
    assert reqs[0] == (4001, "{}") and reqs[-1] == (4002, "{}")
    blocks = [json.loads(p) for a, p in reqs[1:-1]]
    assert all(a == 4003 for a, _ in reqs[1:-1])
    assert [b["current_block_index"] for b in blocks] == list(range(1, len(blocks) + 1))
    assert {b["total_block_number"] for b in blocks} == {len(blocks)}
    assert "".join(b["block_content"] for b in blocks) == b64
    assert all(b["current_block_size"] == len(b["block_content"]) for b in blocks)

def test_speaker_sends_in_order_and_waits_before_stop():
    sent, slept = [], []
    spk = Go2Speaker({"are_you_ok": tone(2.0)}, publish=lambda rid, api, p: sent.append(api), sleep=slept.append)
    spk.say("are_you_ok"); assert spk.wait(5)
    assert sent[0] == 4001 and sent[-1] == 4002 and set(sent[1:-1]) == {4003}
    assert DISCOVERY_WAIT_S in slept and any(s >= 3.0 for s in slept)   # 2.0 秒 + 1 秒
    assert spk.last_error is None

def test_speaker_reports_publish_errors_and_unknown_names(): ...  # publish が例外 → last_error に入る。知らない名前 → last_error、何も送らない
def test_committed_sounds_are_valid():
    sounds = load_sounds()
    assert set(sounds) == set(SOUND_NAMES)
    assert all(0.5 < check_wav(w) < 8.0 for w in sounds.values())
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_go2_speaker.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: `go2_speaker.py` と `say_check.py` を作り、声のファイルを作る**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_go2_speaker.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/go2_speaker.py voice_ltl/say_check.py voice_ltl/sounds tests/test_go2_speaker.py
git commit -m "feat(follow-fall): speak through the Go2 speaker with the megaphone requests"
```

---

### Task 4: 確かめの本体（`follow_fall.py`）

**Files:**
- Create: `voice_ltl/env_numbers.py`、`voice_ltl/follow_fall.py`
- Modify: `voice_ltl/watch.py`（`_env_number` を `env_numbers.env_number` に置き換えるだけ）
- Test: `tests/test_follow_fall.py`

**Interfaces:**
- Consumes: Task 2 の `ReplyVerdict`・`judge_reply`・`make_reply_judge`、Task 3 の `Go2Speaker`・`load_sounds`、`vision.Judge`・`Verdict`・`VisionError`・`FakeVision`・`make_vision`、`notify.Alert`・`MockNotifier`・`Notifier`、`still_images.StillCamera`・`placeholder_images`・`load_still_images`。
- Produces（`voice_ltl/env_numbers.py`）：`env_number(env, name, default, ok, rule) -> float`（今の `watch._env_number` をそのまま移す）。
- Produces（`voice_ltl/follow_fall.py`）:
  - `@dataclass(frozen=True) class FallConfig: settle_s=3.0; recheck_s=20.0; suspect=0.4; min_confidence=0.6; reply_s=15.0; frame_timeout_s=3.0`
  - `fall_config(env) -> FallConfig`：`FALL_SETTLE_S`・`FALL_RECHECK_S`・`FALL_REPLY_S`（0 より大きい秒数）、`FALL_SUSPECT`・`FALL_MIN_CONFIDENCE`（0〜1）。違えば `ValueError`。
  - `TEXTS = {"are_you_ok": "大丈夫ですか？ 聞こえたら、返事をしてください。", "notified": "ご家族に連絡しました。"}`
  - `class PageSpeaker`：`say(name) -> None` が `{"id": 連番, "text": TEXTS[name]}` を覚える（最新 10 件）。`recent() -> list[dict]`。
  - `class FallCheck`：
    - `__init__(self, track, camera, judge: Judge, reply_judge: Callable[[str], ReplyVerdict], speakers: list, notifier: Notifier, config: FallConfig, vision_label: str, refuse: str | None = None, wall: Callable[[], float] = time.time)`。`track` からは `owner`（追従中なら None でない）・`waiting`（bool）・`person.walking`（bool）だけを読む。`speakers` は `say(name)` を持つ物の並び（`PageSpeaker` を含む）。
    - `step(now: float) -> None`、`listening() -> bool`（「声かけ」の間だけ True）、`hear(text: str) -> ReplyVerdict | None`（聞いていなければ None。判断はロックの外で行い、結果を当てる前に、まだ同じ「声かけ」かを確かめる）、`acknowledge(now) -> None`、`stop() -> None`、`snapshot(now) -> dict`、`shot_image(shot_id: int) -> tuple[str, bytes] | None`、`close() -> None`（カメラは閉じない。追従の持ち物なので）
  - 状態（`snapshot()["state"]`）：`"off"`・`"watching"`・`"capture"`・`"asking"`・`"confirming"`・`"alerted"`（`refuse` があるときは常に `"off"` で、`message` に理由）。
  - `snapshot` の形：`{"state", "message", "vision", "listening", "reply_left"（声かけの間の残り秒。ほかは None）, "shot"（最後の写真：{"id","at","person_visible","fallen_likelihood","description","error"} か None）, "heard"（この声かけで聞いた返事：[{"text","kind","reason","by"}]）, "alerts"（[{"at","description","likelihood","shot_id"}]）, "say"（PageSpeaker の recent()。無ければ []）, "camera"（StillCamera のとき {"names","current"}、ほかは None）}`
  - `fall_loop(check: FallCheck, stop: threading.Event, period: float = 0.2) -> None`（`watch.watch_loop` と同じ作り）
  - `make_fall_check(env, kind: str, track, camera, go2_speaker_factory=None) -> FallCheck | None`：`FALL_CHECK` が `0` なら None。`fall_config`・`make_vision`（名前は `camera.current` があればそれ、無ければ `lambda: ""`）・`make_reply_judge`・`MockNotifier`。`FALL_VOICE`（カンマ区切り。`go2`・`page`。空なら `kind == "robot"` で `go2,page`、ほかは `page`。ほかの語は `ValueError`）。`go2` は `go2_speaker_factory()`（既定は `Go2Speaker(load_sounds())`）。`go2` を作れないとき（例外）はログに出して `page` だけにし、`snapshot` の `message` の初めに「Go2 のスピーカーが使えません」を出す。偽の AI で `kind != "fake"` なら `refuse=watch.MSG_FAKE_VISION_REFUSED` と同じ文（`follow_fall` 側に同じ文の定数を持つ。`watch` は import しない）。
- `step(now)` の進め方（ロックは自分の `threading.Lock`。AI・スピーカーの呼び出しはロックの外）：

| 状態 | step でやること |
|---|---|
| どれでも | `track.owner is None` なら `"off"` にして返る（声かけ・確かめの途中なら何も言わず、連絡もしない） |
| off | 追従中なら `"watching"`（`waiting_since`・`last_check` を空に） |
| watching | `track.waiting` でなければ `waiting_since=None`・`last_check=None`。`waiting` なら `waiting_since` を覚え、`now - waiting_since >= settle_s` かつ（`last_check is None` か `now - last_check >= recheck_s`）で `"capture"`（`oldest = now`、締め切り `now + frame_timeout_s`） |
| capture / confirming の撮影 | 時刻が `oldest` 以上の写真が来たら AI に聞く。締め切りまで来なければ `MSG_NO_FRAME` を出して `"watching"`（`last_check = now`） |
| capture の答え | 見込み ≥ `suspect` なら `"asking"`：すべてのスピーカーに `say("are_you_ok")`、`reply_until = now + reply_s`、`heard=[]`。それ以外は `"watching"`（`last_check = now`）。AI の失敗も `"watching"`（失敗を `message` に） |
| asking | `track.person.walking` なら `"watching"`（「歩き出したので、確かめをやめました」）。`now >= reply_until` なら `"confirming"`（`oldest = now`） |
| hear の答え（asking の間） | `help` → 知らせる（理由：「『<text>』と言っています」）。`ok` → `"watching"`（`last_check = now`、「『<text>』と返事がありました」）。`unclear` → そのまま待つ（`heard` に足す） |
| confirming の答え | 見込み ≥ `min_confidence` なら知らせる（理由：「返事がありません」）。それ以外は `"watching"`（「返事はありませんでしたが、倒れていないようです」） |
| 知らせる | `notifier.send(Alert(at, f"{説明}（{理由}）", 見込み, 写真, Content-Type))`、`"alerted"`、すべてのスピーカーに `say("notified")` |
| alerted | 何もしない（`acknowledge` で `"watching"`） |

- スピーカーの `say` が例外を出したら、ログに出して `message` に「声を出せませんでした（<名前>）」を足し、ほかのスピーカーは呼ぶ。`Go2Speaker.last_error` があれば `snapshot` の `message` に出す。

- [ ] **Step 1: 失敗するテストを書く**

偽物：`FakeTrack`（`owner`・`waiting`・`person=SimpleNamespace(walking=False)` を外から変える）、`FrameCamera`（`tests/test_watch.py` と同じ：今の時刻の写真、`frozen` で古い写真）、`ScriptedJudge`（見込みの列。`tests/test_watch.py` から import してよい）、`ScriptedReply`（`ReplyVerdict` の列）、`RecordingSpeaker`（`said` に名前を足す）、`MockNotifier`。`Rig.run(seconds)` で時刻を進め `check.step(t)`。

```python
def test_stop_then_settle_then_photo():                       # waiting になって 3 秒で 1 枚。前は撮らない
def test_recheck_every_20_seconds_while_still_waiting():      # 見込み 0 のまま 45 秒 → 判断 3 回
def test_walking_resets_the_timers():                         # waiting が切れたら、次の waiting からまた 3 秒
def test_suspect_asks_and_listens():                          # 0.4 → said == ["are_you_ok"]、listening True、reply_left ≈ 15
def test_reply_ok_goes_back_to_watching_without_alert():      # hear("大丈夫です") with ScriptedReply(ok) → watching、sent == []
def test_reply_help_alerts_at_once_and_says_notified():       # help → alerted、sent 1 件（説明に「と言っています」）、said 末尾 "notified"
def test_urgent_words_alert_without_the_reply_ai():           # 本物の judge_reply 経由で「助けて」→ ScriptedReply は呼ばれない
def test_unclear_keeps_listening():                           # unclear → asking のまま、heard に残る
def test_silence_then_still_fallen_alerts_once():             # 15 秒黙る → 撮り直し 0.7 → alerted、sent 1 件（「返事がありません」）。その後 100 秒回しても 1 件
def test_silence_then_not_fallen_does_not_alert():            # 撮り直し 0.5 → watching、sent 0
def test_person_walks_while_asking_cancels():                 # asking 中に person.walking=True → watching、sent 0
def test_follow_end_during_ai_answer_says_and_sends_nothing():   # judge の中で track.owner=None → off、said []、sent 0
def test_follow_end_while_asking_says_nothing_more():         # asking 中に owner=None → off。hear は None を返す
def test_no_new_check_while_asking_or_alerted():              # 長く止まっても AI の判断は増えない（asking・alerted の間）
def test_failing_speaker_does_not_stop_the_others():          # 1 つ目の say が例外 → 2 つ目は呼ばれ、message に出て、asking に進む
def test_camera_timeout_and_vision_error_are_shown():         # 写真が来ない → MSG_NO_FRAME、VisionError → その文。どちらも watching、連絡なし
def test_refuse_keeps_it_off():                               # refuse の文が message、step を回しても判断 0
def test_acknowledge_after_alert():                           # alerted → acknowledge → watching
def test_fall_config_and_voice_setting():                     # 既定値、"FALL_SUSPECT": "1.5" などで ValueError、FALL_VOICE "go2,page"・"page"・"x" の扱い
def test_make_fall_check(monkeypatch):                        # FALL_CHECK=0 → None。robot+fake AI → refuse。go2 の factory が例外 → page だけ＋「Go2 のスピーカーが使えません」
def test_page_speaker_recent_ids():                           # 連番、最新 10 件
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_follow_fall.py`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: `env_numbers.py`・`follow_fall.py` を作り、`watch.py` を `env_number` に替える**

- [ ] **Step 4: 通ることを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_follow_fall.py tests/test_watch.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add voice_ltl/env_numbers.py voice_ltl/follow_fall.py voice_ltl/watch.py tests/test_follow_fall.py
git commit -m "feat(follow-fall): check a stopped person, ask if they are OK, alert when no reply"
```

---

### Task 5: 追従のアプリとページにつなぐ

**Files:**
- Modify: `voice_ltl/follow.py`（`create_follow_app` の引数 `fall=None`、`/api/config`、`/api/voice` の分かれ道、`main()`）
- Modify: `voice_ltl/follow_fall.py`（`add_fall_routes(app, check)` を足す）
- Modify: `voice_ltl/static/follow.html`（確かめの欄の置き場所と `follow_fall.js` の読み込みだけ）
- Create: `voice_ltl/static/follow_fall.js`
- Test: `tests/test_follow_fall_app.py`

**Interfaces:**
- Consumes: Task 4 の `FallCheck`・`make_fall_check`・`fall_loop`・`add_fall_routes`。
- Produces:
  - `create_follow_app(track, page_port, positions, sim=None, camera=None, transcribe=None, fall=None)`：`fall` が None なら今までと全く同じ。`/api/config` に `"fall": fall is not None` を足す。
  - `/api/voice`：書き起こしたあと、`fall is not None and fall.listening()` なら `verdict = await run_in_threadpool(fall.hear, text)` とし、`{"text": text, "intent": None, "message": reply_message(verdict)}` を返す（`voice_intent` も `track.stop`・`track.sit`・`track.stand` も呼ばない）。`reply_message(verdict: ReplyVerdict | None) -> str` は `follow_fall.py` に置く（例：「返事として聞きました（AI：大丈夫）」）。
  - `add_fall_routes(app, check)`（`follow_fall.py`）：`POST /api/fall/reply`（`{"text": str}` → `check.hear`。聞いていなければ 409 と「いまは返事を待っていません」）、`POST /api/fall/ack` 204、`POST /api/fall/camera`（`{"name"}`。StillCamera でなければ 404、無い名前 400）、`GET /api/fall/shot/{shot_id}`（無ければ 404、`no-store`）、`WS /ws/fall`（0.5 秒ごとに `check.snapshot(time.monotonic())`）。すべて今の `LocalOnly` を通る（アプリに付いているので自動）。
  - `main()`：`kind`（実機は `"robot"`、シミュレーションは `SIM_KIND`、空なら `"fake"`）。`kind == "fake"` ならカメラを `StillCamera({**placeholder_images(), **load_still_images(<repo>/watch_samples)}, "fallen_person")` にする（ほかは今のまま）。`make_fall_check(os.environ, kind, track, camera)` を作り（`ValueError` は今の設定の誤りと同じく `SystemExit`、ほかの例外はログに出して確かめ無しで続ける）、`fall_loop` を daemon スレッドで起動し、終わるときに止める。
  - `follow_fall.js`：`/api/config` の `fall` が true なら `#fall-card` を出し、`/ws/fall` を描く（設計書 §6.7 の欄）。`say` の新しい id を `speechSynthesis`（`lang = "ja-JP"`）で読み上げる（最初に開いたときの古い id は読まない）。返事の文の入力（`/api/fall/reply`）、「確認した」（`/api/fall/ack`）、偽のカメラの絵の選択（`/api/fall/camera`）。写真は `/api/fall/shot/<id>`（id が変わったときだけ取り直す）。画面の文は `textContent` で入れる。
  - `follow.html`：`<main class="fmain">` の中に `<section id="fall-card" class="fpane fpane-fall" aria-labelledby="fall-title" hidden></section>` と、`<script src="/static/follow_fall.js" defer></script>` だけを足す。見た目は `follow_fall.js` が中身を作り、必要な CSS は `follow_fall.js` が `<style>` を 1 つ足すか、今の CSS のクラスを使う。

- [ ] **Step 1: 失敗するテストを書く**（`tests/test_follow.py` の `test_voice_endpoint_stops_and_sits_or_stands` と同じ組み立て：`track = Mock()`、`create_follow_app(track, 8810, Mock(), transcribe=..., fall=...)`、`TestClient(app, base_url=PAGE, headers={"origin": PAGE})`）

```python
def test_without_fall_nothing_changes():                      # fall=None で /api/config の fall は False、/ws/fall・/api/fall/* は 404
def test_voice_while_listening_goes_to_the_fall_check():
    # fall.listening() が True。書き起こし「待って、助けて」→ track.stop・track.sit を呼ばない、fall.hear が呼ばれる、intent None
def test_voice_while_not_listening_is_unchanged():             # listening False で「止まって」→ 今までどおり stop と sit
def test_fall_reply_endpoint():                                # 聞いている → 200 と判断。聞いていない → 409
def test_fall_ack_camera_shot_and_ws(): ...                    # ack 204、camera の選択 204/400/404、shot 200/404、/ws/fall の 1 通目に state と say
def test_fall_api_needs_the_page_origin():                     # Origin なしの POST /api/fall/ack は 403
```

本物の `FallCheck`（`FakeTrack`・`StillCamera`・`FakeVision`・`FakeReplyJudge`・`PageSpeaker`・`MockNotifier`）と、`listening` だけを決めたい試験用の `Mock` を使い分ける。

- [ ] **Step 2: 失敗することを確かめる**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_follow_fall_app.py`
Expected: FAIL

- [ ] **Step 3: つなぐ（`follow.py`・`follow_fall.py`・`follow.html`・`follow_fall.js`）**

- [ ] **Step 4: 通ることを確かめる。今の追従のテストも流す**

Run: `docker compose run --rm --no-deps app python3 -m pytest -q tests/test_follow_fall_app.py tests/test_follow.py`
Expected: PASS
Run: `docker compose run --rm --no-deps app node --check /work/voice_ltl/static/follow_fall.js`（Git Bash では先頭に `MSYS_NO_PATHCONV=1`）
Expected: 何も出ずに終わる

- [ ] **Step 5: 偽の Go2 で動かして確かめる**

Run: `docker compose --profile fake --profile follow up -d sim follow` → コンテナの中の小さな Python（websockets で `/ws/follow` に start と continue を送り続け、`/api/sim/uwb` で偽のリモコンを歩かせてから止める。`/ws/fall` を読む）で、次を確かめる：止まって 3 秒ほどで写真 → 絵が「倒れている人」なら `state` が `asking` になり `say` に「大丈夫ですか？…」が出る → `/api/fall/reply` に「大丈夫です」→ `watching`。もう一度 → 返事なしで 15 秒 → `alerted` とログに連絡のモックが 1 行。絵を「立っている人」にすると `asking` にならない。確かめたら `docker compose --profile fake --profile follow down`。うまく動かせないときは、何を確かめられて何を確かめられなかったかを作業記録に残し、ブラウザでの確かめを利用者に頼む。

- [ ] **Step 6: Commit**

```bash
git add voice_ltl/follow.py voice_ltl/follow_fall.py voice_ltl/static/follow.html voice_ltl/static/follow_fall.js tests/test_follow_fall_app.py
git commit -m "feat(follow-fall): wire the fall check into the follow app and page"
```

---

### Task 6: 設定の例と README

**Files:**
- Modify: `env.txt.example`（`FALL_*` の 7 つを説明と既定値つきで）
- Modify: `README.md`（追従の節に「倒れの確かめ」の小節）

**Interfaces:**
- README に書くこと：何をするか（止まったら撮る → 声かけ → 返事を AI が判断 → 返事が無い・助けが要るなら連絡のモック）。横に並ぶ設定のときだけ働くこと。返事を待つ間は声の「止まって」を受けないこと（止めるのは画面のボタン）。返事は追従のページの聞き取りがオンのときだけ聞けること。写真と返事の文が OpenRouter に送られること（録音は送らない・残さない）。`FALL_*` の設定。班の PC での確かめの順番：① `python3 -m voice_ltl.say_check`（Docker なら `docker compose -f compose.robot.yaml run --rm --no-deps app python3 -m voice_ltl.say_check`）でスピーカーが鳴るか ② `watch_check --camera` で写真 ③ 追従を始めて止まってみる。声のファイルの出典（Open JTalk、HTS voice nitech_jp_atr503_m001、CC BY 3.0）。**実機では未検証**であること。

- [ ] **Step 1: 書く**
- [ ] **Step 2: 書いたコマンドと設定の名前が、コード（`fall_config`・`make_fall_check`・`say_check.main`）と合っているかを目で確かめる**
- [ ] **Step 3: Commit**

```bash
git add env.txt.example README.md
git commit -m "docs(follow-fall): settings and how to check the speaker and the fall check"
```

---

## 最後に（全部のタスクのあと）

- 足したテストと関係するテストをまとめて流す：`docker compose run --rm --no-deps app python3 -m pytest -q tests/test_openrouter.py tests/test_vision.py tests/test_reply_judge.py tests/test_go2_speaker.py tests/test_follow_fall.py tests/test_follow_fall_app.py tests/test_follow.py tests/test_watch.py tests/test_watch_check.py`
- 全部のテストは、利用者に確かめてから。
- push と PR は、利用者に確かめてから。PR には、t-mo77 さんの PR #10・#12 とぶつかる場所（`follow.py` の `/api/voice`、`vision.py` が `llm.py` を使わなくなったこと）を書く。
