# 追従のページの声の操作（「来て」「止まって」）実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 追従のページを開いたらスイッチなしでそのままブラウザのマイクを聞き始め、「止まって」で追従を止め、「来て」で追従を始める。

**Architecture:** ブラウザが AudioWorklet で 20 ms ごとの音を受け、音の大きさで声の区切りを切り出して 16 kHz・16 bit・mono の WAV にし、`POST /api/voice` へ 1 つずつ送る。PC は `voice_ltl/stt.py` の `Transcriber`（faster-whisper）で文字にし、ROS も Whisper も要らない判定の関数 `voice_ltl/voice_command.decide` で "stop" / "come" / None を決める。"stop" は PC がその場で `track.stop(confirm=True)` を呼び（停止ボタンと同じ）、ページも停止の表示をする。"come" はページが開始ボタンと同じ処理（`startFollowing()`）をする（持ち主の印と心拍はページのまま）。

**Tech Stack:** Python 3.10・FastAPI・faster-whisper 1.2.1（PyAV）・ブラウザの素の JavaScript（AudioWorklet、ビルドなし）・node の組み込みテスト（ホストだけ）。

**Spec:** `docs/superpowers/specs/2026-12-02-follow-voice-design.md`（このブランチで `.superpowers/sdd/2026-12-02-follow-voice/design.md` から写す）

## Global Constraints

- ブランチ `feat/follow-voice` を `chore/remove-voice-page` の先から切る。PR の base は `chore/remove-voice-page`（積み重ね）。push と PR はコントローラが出す。マージしない。
- 声は足すもの。停止ボタン・`/api/stop`・心拍（`HEARTBEAT_TIMEOUT` 3.0 s）・障害物よけ・ClassicWalk の見張り（PR #8 の `_enter_classic`・`_keep_classic`）の動きを変えない。
- 声の処理の失敗（マイクが使えない・文字にできない・送れない・モデルが読めない）は画面に出すだけ。追従は続き、`/api/voice` は 500 を返さない。
- 新しい Python の依存を足さない（faster-whisper・av は既にある）。Docker のイメージに node を足さない。ページの JavaScript はビルドなしの素の JS。
- 画面の文はすべて日本語。
- `voice_ltl/web.py` の `LocalOnly` をそのまま通す（`/api/voice` もページの Host と Origin だけ）。
- テストは Docker で回す：`docker run --rm --network none -v <worktree>:/work -e PYTHONDONTWRITEBYTECODE=1 -w /work go2-voice-ltl:dev python3 -m pytest -q -p no:cacheprovider -m "not slow" <paths>`。env.txt がある場所でだけ `-v /dev/null:/work/env.txt:ro` を足す（コンテナから読めなくする）。env.txt が無い場所で足すと、Docker Desktop がホストに空の env.txt を作る。JS のテストはホストの node：`node --test tests/js/`。
- env.txt を開かない・表示しない・作らない。利用者のコンテナ（go2-gazebo-1・go2-app-1）に触らない。自分の compose は `-p go2fv`・`GO2_UI_PORT=8815`。

## Review Focus

1. 人がそばで普通に話す（「ちょっと来て」「これ着てみて」「来てる？」「ついてきてくれた」）→ 動き出さない。T1 `test_come_only_when_the_whole_utterance_is_come` と `test_everyday_sentences_do_nothing`。
2. 追従中に言った「止まって」→ 文字になった時点で PC が止める。止めるのに失敗しても 500 にならず、文で返す。T2 `test_stop_stops_the_track_on_the_server` と `test_stop_failure_is_reported_not_raised`。
3. マイクが無い・許可されない・ブラウザが押すまで音を止める → ページに理由を出し、追尾のボタンはそのまま使える。T4 Step 2 のブラウザの確かめ。
4. モデルが読めない（初回にネットが無い等）・文字起こしが例外 → 200 で "聞き取れませんでした" 系の文、command は null。追従はそのまま。T2 `test_transcriber_error_is_a_message`。
5. テレビや長い雑音 → 区切りは 4.0 s で切る（ページ）。1,000,000 byte を超える本文は 413（PC）。T3 `segmenter cuts at the max length`、T2 `test_too_large_is_413`。
6. 伏せている・立ち上がり中・追従中の「来て」→ 勝手に立たせず、開始もしない（追従中）か、開始が今の文で断られる（伏せ：「Go2 を立たせてから追尾を開始してください」）。T3 `come does nothing while a session runs`、T4 の E2E。

## File structure

| ファイル | 中身 | タスク |
|---|---|---|
| `voice_ltl/voice_command.py`（新） | `normalize`・`decide`・`VoiceListener`・`MAX_VOICE_BYTES` | T1・T2 |
| `voice_ltl/stt.py` | `Transcriber` に `cpu_threads` と `load()` を足す | T2 |
| `voice_ltl/follow.py` | `create_follow_app(..., voice=None)`、`POST /api/voice`、`/api/config` の `voice`、`main()` で `VoiceListener` を作り先読み | T2 |
| `voice_ltl/static/follow_voice.js`（新） | `VoiceSegmenter`・`encodeWav`・`downsample`（ブラウザと node の両方で読める） | T3 |
| `voice_ltl/static/follow_voice_worklet.js`（新） | AudioWorkletProcessor：20 ms の Float32 の塊をメインへ送る | T3 |
| `voice_ltl/static/follow.js`・`follow.html`・`style.css` | 開いたらすぐ聞く・表示・`startFollowing()`/`stopFollowing()` への切り出し・声の配線 | T3 |
| `tests/test_voice_command.py`・`tests/test_follow_voice.py`（新） | T1・T2 のテスト | T1・T2 |
| `tests/js/follow_voice.test.js`（新） | node の組み込みテスト | T3 |
| `docs/follow_voice.md`（新）・`README.md`・`env.txt.example`・`scripts/setup_local.sh`・`docs/superpowers/specs/…`・`docs/superpowers/plans/…` | 使い方・設定・モデルの先読み・設計と計画 | T4 |

---

### Task T1: 言葉の判定（`voice_ltl/voice_command.py`）

**Files:** Create `voice_ltl/voice_command.py`, `tests/test_voice_command.py`

**Interfaces:**
- Produces: `normalize(text: str) -> str`、`decide(text: str) -> str | None`（"stop" / "come" / None）、定数 `STOP_WORDS: tuple[str, ...]`、`COME_UTTERANCES: frozenset[str]`。

- [ ] **Step 1: 失敗するテストを書く**

```python
from voice_ltl.voice_command import decide, normalize

def test_normalize_unifies_width_kana_and_drops_marks():
    assert normalize(" トマッテ！ ") == "とまって"
    assert normalize("来て。") == "来て"
    assert normalize("きてー") == "きて"          # 末尾の ー・っ・〜 を落とす

def test_stop_words_anywhere():
    for t in ("止まって", "とまって", "止まれ！", "ストップ", "ちょっと止まって", "止めて", "停止"):
        assert decide(t) == "stop", t

def test_come_only_when_the_whole_utterance_is_come():
    for t in ("来て", "きて", "来て。", "ついてきて", "ついて来て", "付いて来て", "着て"):
        assert decide(t) == "come", t

def test_everyday_sentences_do_nothing():
    for t in ("ちょっと来て", "これ着てみて", "来てる？", "ついてきてくれた", "今日はいい天気ですね", "", "   "):
        assert decide(t) is None, t

def test_stop_wins_over_come():
    assert decide("来て止まって") == "stop"
```

- [ ] **Step 2: 失敗を見る** — `docker run … pytest -q tests/test_voice_command.py` → ImportError。
- [ ] **Step 3: 実装** — `normalize`：NFKC → カタカナ（U+30A1〜U+30F6）をひらがなへ → 空白と Unicode の分類 P・S・Z を落とす → 末尾の「ー」「っ」「〜」を落とす。`STOP_WORDS = ("止まって", "とまって", "止まれ", "とまれ", "すとっぷ", "止めて", "とめて", "停止")`（`normalize` 後の文に部分一致で "stop"）。`COME_UTTERANCES` は `normalize` 後の完全一致：`{"来て", "きて", "着て", "ついてきて", "ついて来て", "付いてきて", "付いて来て", "着いてきて", "着いて来て"}`。"stop" を先に見る。
- [ ] **Step 4: 通るのを見る** — 同じコマンドで PASS。
- [ ] **Step 5: コミット** — `git add voice_ltl/voice_command.py tests/test_voice_command.py`、`feat(follow): 声の言葉の判定（来て・止まって）`。

### Task T2: PC の受け口（`/api/voice`）

**Files:** Modify `voice_ltl/voice_command.py`, `voice_ltl/stt.py`, `voice_ltl/follow.py`; Create `tests/test_follow_voice.py`

**Interfaces:**
- Consumes: T1 の `decide`。
- Produces:
  - `MAX_VOICE_BYTES = 1_000_000`。
  - `class VoiceListener: __init__(self, transcriber: Callable[[bytes], str]); hear(self, audio: bytes) -> dict` → `{"text": str, "command": "stop"|"come"|None}`。中で `threading.Lock` を持ち、1 つずつ文字にする。`transcriber` の例外は `{"text": "", "command": None, "error": "聞き取れませんでした（音声認識を準備できません）"}` にする。`warm_up(self) -> None`：`transcriber` に `load` があれば、同じ錠の中で呼ぶ（例外はログだけ）。
  - `Transcriber.__init__(self, model_size="small", compute_type="int8", cpu_threads: int = 0)`（0 は faster-whisper の既定）と `Transcriber.load(self) -> None`（未読み込みなら読み、`last_load_seconds` を入れる）。`__call__` は `load()` を使う。
  - `create_follow_app(track, page_port, positions, sim=None, camera=None, voice=None)`。`/api/config` に `"voice": voice is not None` を足す。
  - `POST /api/voice`（本文は音のバイト列、`audio/wav`）：`voice is None` → 503 `{"message": "声の操作は使えません"}`。本文が `MAX_VOICE_BYTES` を超える → 413 `{"message": "音声が長すぎます"}`。それ以外は `run_in_threadpool(voice.hear, body)` の結果に `"message"` を足して 200。command が "stop" のとき、返す前に `track.stop(confirm=True)` を呼び、成功なら message `"「止まって」で止めました"`、`RuntimeError` なら message にその文（200 のまま）。"come" のとき message `"「来て」を聞き取りました"`（開始はページ）。None のとき `"反応する言葉ではありませんでした"`（error があれば error）。
  - `main()`：`FOLLOW_VOICE` が `"0"` でなければ `Transcriber(os.environ.get("WHISPER_MODEL") or "small", cpu_threads=int(os.environ.get("WHISPER_THREADS") or 2))` で `VoiceListener` を作り、デーモンのスレッドで `warm_up()` を呼んでから `create_follow_app(..., voice=listener)`。

- [ ] **Step 1: 失敗するテストを書く**（`fastapi.testclient.TestClient`、`headers={"Origin": "http://localhost:8810"}`、`base_url="http://localhost:8810"`、track は `Mock()`、positions は `Mock()`、transcriber は文を返すだけの関数）

```python
def test_voice_disabled_is_503(): ...                       # voice=None → 503、message
def test_come_is_returned_and_does_not_start(): ...         # 「来て」→ 200, command "come", track.start が呼ばれない
def test_stop_stops_the_track_on_the_server(): ...          # 「止まって」→ track.stop(confirm=True) が 1 回、command "stop"
def test_stop_failure_is_reported_not_raised(): ...         # track.stop が RuntimeError("X") → 200、message "X"
def test_other_words_do_nothing(): ...                      # 「今日はいい天気」→ command None、track.stop も start も呼ばれない
def test_transcriber_error_is_a_message(): ...              # transcriber が例外 → 200、command None、message に「聞き取れませんでした」
def test_too_large_is_413(): ...                            # MAX_VOICE_BYTES + 1 byte → 413
def test_other_origin_is_403(): ...                         # Origin なし → 403（LocalOnly）
def test_config_says_voice(): ...                           # /api/config の voice が True/False
def test_listener_runs_one_at_a_time(): ...                 # 2 つのスレッドから hear → transcriber の同時実行数は最大 1
def test_transcriber_load_is_idempotent(monkeypatch): ...   # faster_whisper.WhisperModel を偽物に差し替え、load() 2 回で作るのは 1 回、cpu_threads が渡る
```

- [ ] **Step 2: 失敗を見る** — `pytest -q tests/test_follow_voice.py` → FAIL。
- [ ] **Step 3: 実装** — 上の Interfaces どおり。`follow.py` は `voice_ltl.voice_command` を読むだけ（`stt` は `main()` の中で読み込む。テストで faster-whisper を読まないため）。
- [ ] **Step 4: 通るのを見る** — `tests/test_follow_voice.py`・`tests/test_voice_command.py`・`tests/test_follow.py`・`tests/test_web.py` が PASS。`tests/test_stt.py` は `-m slow` でネットがあるときだけ（無ければ回さずに報告）。
- [ ] **Step 5: コミット** — `feat(follow): 声の区切りを受けて「止まって」で止める（/api/voice）`。

### Task T3: ページ（開いたらすぐ聞く・区切り・配線）

**Files:** Create `voice_ltl/static/follow_voice.js`, `voice_ltl/static/follow_voice_worklet.js`, `tests/js/follow_voice.test.js`; Modify `voice_ltl/static/follow.js`, `follow.html`, `style.css`

**Interfaces:**
- Consumes: T2 の `POST /api/voice` と `/api/config` の `voice`。
- Produces（`follow_voice.js`、ブラウザでは `window.FollowVoice`、node では `module.exports`）：
  - `class VoiceSegmenter { constructor({sampleRate, onSegment, threshold=0.015, startFrames=3, preRollMs=300, endSilenceMs=500, minMs=300, maxMs=4000, frameMs=20}); push(frame: Float32Array): void; reset(): void }`。音の大きさは RMS。雑音の下限を指数平均（係数 0.05、声でない塊だけ）で追い、しきい値は `max(threshold, noise*3)`。`startFrames` 続けて越えたら始め、`preRollMs` 分を前に付ける。`endSilenceMs` 続けて下回ったら終わり。`minMs` 未満は捨てる。`maxMs` で切る（切ったあとは静かになるまで次を始めない）。`onSegment(samples: Float32Array)`。
  - `downsample(samples: Float32Array, from: number, to=16000): Float32Array`（平均で間引く）。
  - `encodeWav(samples: Float32Array, sampleRate=16000): ArrayBuffer`（RIFF・PCM 16 bit・mono）。
- `follow.js`：開始と停止の中身を `startFollowing()`・`stopFollowing()` に切り出し、ボタンはそれを呼ぶ（動きは変えない）。スイッチは無い（利用者の指示）。`/api/config` の `voice` が true なら、読み込み直後に `startListening()` を呼ぶ：`getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}})` → `AudioContext` → `audioWorklet.addModule("/static/follow_voice_worklet.js")` → 区切り → `downsample` → `encodeWav` → `fetch("/api/voice", {method: "POST", headers: {"Content-Type": "audio/wav"}, body})`。`AudioContext.state` が `"suspended"`（ページを押すまで音を止める Chrome の決まり）なら、`#voice-status` に「画面のどこかを押すと声の操作が始まります」と出し、ページの最初の `pointerdown` か `keydown`（捕まえる側で 1 回だけ）で `resume()` する。送るのは 1 つずつ（送っている間に来た区切りは最新の 1 つだけ残す）。答えが "stop" なら `stopFollowing()`、"come" なら開始ボタンが押せる状態のときだけ `startFollowing()`、押せないときは `#voice-status` に「いまは始められません（追尾中か、立ち上がり中です）」。マイクが無い・許可されないときは `#voice-status` に理由を出す（追尾のボタンはそのまま使える）。`/api/config` の `voice` が false なら声の欄を隠して何もしない。
- `follow.html`：操作のカードに「声の操作」の欄：`#voice-status`（`role="status"`。「聞いています」「マイクが使えません：…」など）・`#voice-heard`（最後に聞き取った文と、した動き）・短い説明（「『来て』で追尾を始め、『止まって』で止めます。止めるボタンとリモコンもいつでも使えます。」）。`follow_voice.js` を `follow.js` より先に読む。

- [ ] **Step 1: 失敗する node のテストを書く**（`tests/js/follow_voice.test.js`、`node:test` と `node:assert`、`require("../../voice_ltl/static/follow_voice.js")`。音は合成：静か＝振幅 0.001 の雑音、声＝振幅 0.2 の 220 Hz の正弦波）

```
test("silence makes no segment")
test("a 0.8 s voice makes one segment with about 300 ms pre-roll")   // 長さ 0.8+0.3+0.5 s ± 0.06 s
test("a 0.1 s click is dropped")                                     // minMs
test("segmenter cuts at the max length")                             // 10 s の声 → 4.0 s で 1 つ、静かになるまで次なし
test("the threshold follows the noise floor")                        // 振幅 0.02 の雑音が続いても区切らない
test("encodeWav writes a 16 kHz mono 16-bit header and clips")       // 44 byte のヘッダ、1.5 → 32767
test("downsample 48k to 16k keeps the length ratio")
```

- [ ] **Step 2: 失敗を見る** — `node --test tests/js/` → FAIL（ファイルが無い）。
- [ ] **Step 3: 実装** — 上の Interfaces どおり。`follow.js` の切り出しで開始・停止・心拍の動きが変わらないこと（diff で確かめる）。
- [ ] **Step 4: 通るのを見る** — `node --test tests/js/` が PASS。`tests/test_follow.py`（静的ファイルの配信）も PASS。
- [ ] **Step 5: コミット** — `feat(follow): ページを開いたらマイクを聞き、「来て」「止まって」に反応する`。

### Task T4: シミュレーションでの確かめ・文書・設定

**Files:** Create `docs/follow_voice.md`, `docs/superpowers/specs/2026-12-02-follow-voice-design.md`, `docs/superpowers/plans/2026-12-02-follow-voice.md`; Modify `README.md`, `env.txt.example`, `scripts/setup_local.sh`

- [ ] **Step 1: 試しの音を作る**（リポジトリの外、スクラッチの場所）：`say -v Kyoko -o x.aiff "来て"` → `afconvert -f WAVE -d LEI16@16000 x.aiff x.wav`。作るのは「来て」「止まって」「ついてきて」「今日はいい天気ですね」「これ着てみて」。それぞれ前後に 1 秒の無音を付ける。Kyoko が無ければ ja_JP の別の声。
- [ ] **Step 2: 偽の Go2 で通しで確かめる** — `GO2_UI_PORT=8815 docker compose -p go2fv --profile fake up -d`（README の偽の Go2 の起動に合わせる）。Chromium を `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream --use-file-for-fake-audio-capture=<wav>` で起動し（Playwright。ホストのキャッシュの Chromium を使う）、`http://localhost:8815` を開く。1 回目は `--autoplay-policy=no-user-gesture-required` を付けて、開いただけで「聞いています」になることを確かめる。2 回目は付けずに開き、「画面のどこかを押すと…」が出て、「立たせる」を押したら聞き始めることを確かめる。それから立たせる。Expected：「来て」の音 → 追尾が始まる、「止まって」の音 → 止まる、「今日はいい天気ですね」「これ着てみて」→ 動かない、伏せているときの「来て」→ 「Go2 を立たせてから追尾を開始してください」。言い終わりから動きまでの時間を 5 回ずつ測る。中央値が 2.0 s を超えたら、`WHISPER_MODEL` の既定を `base` にして測り直し、良い方を既定にする（数は `docs/follow_voice.md` に書く）。終わったら `docker compose -p go2fv … down --remove-orphans`。
- [ ] **Step 3: 文書と設定** — `docs/follow_voice.md`（使い方：開いたらすぐ聞くこと、最初の 1 回のマイクの許可、押すまで止められたときのこと、実機の PC で Chrome を `--autoplay-policy=no-user-gesture-required` で開くやり方、`http://localhost` で開くこと、`FOLLOW_VOICE=0` で切れること、言葉の一覧と判定のきまり、止めるボタンとリモコンが優先、実機では未確認（PC のマイク・距離・騒音）、Step 2 の数）。README の追尾の節に 3〜5 行と `docs/follow_voice.md` へのつなぎ。`env.txt.example` に `FOLLOW_VOICE`（既定 1）・`WHISPER_MODEL`（既定 small）・`WHISPER_THREADS`（既定 2）。`scripts/setup_local.sh` の最後で Whisper のモデルを 1 回読み込んでおく（ネットがあるうちに。失敗しても setup は止めず、文を出す）。設計と計画を `docs/superpowers/` に写す。
- [ ] **Step 4: 全部のテスト** — Docker の全テスト（`-m "not slow"`）と `node --test tests/js/` が PASS。
- [ ] **Step 5: コミット** — `docs(follow): 声の操作の使い方と、シミュレーションでの確かめ`。

## 実装で計画から変えたこと

- T3 の `VoiceSegmenter` の `minMs` は 300 ではなく 120 ms。長さは「話した長さ」（区切りの中で、しきい値の半分を越える最初の塊から最後の塊まで）で見る。ふつうの速さの「来て」（`say -v Kyoko "来て"`）は大きい部分が 0.10〜0.12 s しかなく、300 ms でも、大きい部分だけを数える 120 ms でも捨てた。設計は区切りの細かい値を「作る人に任せること」にしている。テスト「a 0.1 s click is dropped」はそのまま（塊の切れ目に合った 0.1 s）。
- T3 の送り方は「最新の 1 つだけ残す」ではなく、`VoiceQueue`（`follow_voice.js`）で順に新しい 3 つまで待たせる（それより来たら、待っている中のいちばん古いものを捨てる）。送っている間に言った「止まって」を、あとの短い物音で捨てないため。はじめは「いちばん新しいものと入れ替える」にしていたが、待っている最後が「止まって」だと次の物音で捨ててしまうので（レビュー）、いまの言葉を優先する方にした。
- T3 の `VoiceSegmenter` は、しきい値を続けて越えるのが 60 ms（塊 3 つ）までの音（足音・物音）では、話し終わりの `endSilenceMs` の待ちを戻さない（その塊は数えずに待つ）。塊 3 つより長く続けて越える音が無い区切りは送らない。`maxMs` で切ったあとは、静かになるまで、ただし 1 s までしか次を始めない（計画は「静かになるまで」）。レビューで、歩く Go2 の足音のような短い音がくり返すと、区切りが毎回 4 s まで延び、切ったあとは静かにならないので聞かなくなる（「止まって」を聞き逃す）と分かったため。
- T2 の `VoiceListener.hear` は、`warm_up` がモデルを読んでいる間は錠を待たずに `MODEL_LOADING`（「音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）」）を返す。初回はダウンロードで数分かかり、その間の「止まって」を読み終わってから実行すると、その間にボタンで始めた追尾を止めてしまう（レビュー）。
- T2 の `main()` の声の操作の作り方は `voice_listener(env)` に切り出した。`FOLLOW_VOICE` は `0` のほか `false`・`off`・`no` でも切る。`WHISPER_THREADS` が 1 以上の整数でないときは、`int()` の例外で追尾のページが起動しなかったので、ログに出して 2 で動かす（声の失敗で追尾を止めない）。
- T3 の「来て」で始めてよいかの記録（開始ボタンが押せない間と止めた時刻）は、`follow.js` から `follow_voice.js` の `StartGate` に移し、node でテストする（レビュー：`voiceAction` だけがテストされていた）。
- T1 の `decide` は、`STOP_WORDS` を見る前に `NOT_STOP`（「まとめて」「まとまって」）を外す。部分一致では、ふだんの「まとめて」で止まっていた（レビュー）。「止まってる？」「一時停止」は止める側に倒したまま、テストで固めた。
- T3 の `maxMs`（4 s）で切った区切りは、計画のとおり捨てずに送る。設計の「長すぎるものは捨てる」とは違う（設計に書き足した）。話し声や雑音が続く中で言った「止まって」を捨てないため。「来て」は区切り全体が「来て」のときだけなので、切った区切りで動き出すことはない。
- T4 Step 2 で `small` の中央値（「来て」→ 動き出す）は 2.0 s を超え、`base` の方が速かったが、`WHISPER_MODEL` の既定は `small` のまま。設計の「モデルは環境変数 `WHISPER_MODEL`（既定はいまのまま）」を計画より優先した。数は `docs/follow_voice.md`。設計の「反応まで 1 秒前後（推測）」には `small` でも `base` でも届かない。どちらを既定にするかは利用者が決める。
- T2 の `voice_listener(env)` は、`voice_ltl.stt` を読めない・`Transcriber` を作れないなど、どんな失敗でもログに出して `None` を返す（声なしで追尾のページを動かす）。`ImportError` で追尾のページが起動しなかった（最終レビュー）。
- T2 の `POST /api/voice` は、「止まって」で `track.stop` が `RuntimeError` 以外の例外を出しても、ログに出して停止を確かめられない文を 200 で返す（500 にしない。最終レビュー）。`/api/stop` は変えない。
- T2 の `MAX_VOICE_BYTES` は 1,000,000 ではなく 262,144（256 KiB）。ページが送るのは最長 4 s（WAV で 128,044 byte）なので（最終レビュー）。
- T2 の `VoiceListener` は、モデルを `warm_up` か裏のスレッドでだけ読み、`hear` では読まない。先読みが失敗したあとの `hear` が錠を持ったままモデルを読み（ダウンロード）、そのあいだ届いた「止まって」が数分後に実行されていた（最終レビュー）。読み終わる前の区切りには、すぐ `MODEL_LOADING`（読めなかったあとは `HEAR_FAILED`）を返し、読めなかったあとは裏で読み直す。
- T3 の `follow.js` は、`follow_voice.js` を読めない（`window.FollowVoice` が無い）ときも例外を出さず、何も覚えない `StartGate` の代わりで追尾のボタンを動かし、声の欄に「声の操作を使えません」と出してマイクを使わない（最終レビュー）。node の vm でにせの DOM の上に `follow.js` を読み込むテスト（`tests/js/follow_page.test.js`）で確かめる。
- T3 の声の答えからページがすること（`sendVoice`：送る → `StartGate.action` → 開始・停止ボタンと同じこと）と、「いまは始められません」を 5 s 出して戻す声の欄（`VoiceStatus`）は、`follow.js` から `follow_voice.js` に移し、開始・停止などをページから渡して node でテストする（最終レビュー：`follow.js` のつなぎにテストが無かった）。「いまは始められません」は、戻すときに前の表示の写しではなく、そのときのマイクの様子を出す。
- T2・T3：PC は音声認識のモデルが使えるか（`loading`・`ready`・`failed`）を `GET /api/voice/state` で返し、ページはマイクが聞いていても、使えるまで声の欄を「音声認識のモデルを読み込んでいます…」（待ち）か「音声認識を使えません」（エラー）にする。2 秒ごとに聞き、使えるようになったら聞かない（最終レビュー：モデルの読み込み中や失敗のときも、緑の「聞いています」が出ていた）。
- T2 の `voice_listener(env)` は、`faster_whisper` と `ctranslate2` も読めるか確かめる。`voice_ltl.stt` は faster-whisper をモデルを読むとき（`load`）にだけ読むので、無いときも声の欄を出したまま、モデルの読み込みで失敗していた（説明書には、声の操作なしで起動すると書いてあった）。
- T3：ページはモデルが使えるようになってからも、10 秒ごとに `GET /api/voice/state` を見る。`/api/voice` の答えが `MODEL_LOADING`・`HEAR_FAILED` のときも、声の欄をすぐ読み込み中・読み込めないに戻す。追尾のページを起動し直すと、開いたままのページが緑の「聞いています」のままだった。読み込めないときの文は「音声認識のモデルを読み込めません（…）」にした（ネットのせいだけにしない）。
- T3 の `follow.js` は、使う部品（`StartGate`・`VoiceStatus`・`VoiceSegmenter`・`VoiceQueue`・`sendVoice`）のどれかが関数でない `FollowVoice`（キャッシュの古い `follow_voice.js` など）を、無いときと同じに扱う。PC はページの JS・CSS を `Cache-Control: no-cache` で渡す。
