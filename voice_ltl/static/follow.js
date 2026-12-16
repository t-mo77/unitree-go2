const startButton = document.getElementById("follow-start");
const stopButton = document.getElementById("follow-stop");
const standButton = document.getElementById("follow-stand");
const lieDownButton = document.getElementById("follow-lie-down");
const sitButton = document.getElementById("follow-sit");
const walkModeSelect = document.getElementById("walk-mode-select");
const walkStateLabel = document.getElementById("go2-walk-state");
const statusText = document.getElementById("follow-status");
let currentSocket = null;
let simulating = false;
let simHuman = false;
let postureOperation = null;
let stopping = false;
// 声の操作の部品（follow_voice.js の FollowVoice）。声は足すもの：読めなかったときや、使う部品の
// どれかが無いとき（古い follow_voice.js をキャッシュから読んだなど）は声の操作だけを使わず、
// 追尾のボタンはそのまま動かす（ここで例外を出すと、ボタンが 1 つも動かず、設定も位置も読まない）。
const VOICE_PARTS_USED = ["VoiceSegmenter", "VoiceQueue", "StartGate", "wavBlob", "micTitle"];
const voiceParts = VOICE_PARTS_USED.every((name) => typeof window.FollowVoice?.[name] === "function")
  ? window.FollowVoice : null;
// 止める操作を数える（follow_voice.js の StartGate）。区間を録り始めてから止めたら、その「来て」では始めない。
// 部品が無いときは、何も数えない門（声の操作は動かさない）。
const startGate = voiceParts ? new voiceParts.StartGate() : { ticket: () => 0, stopped() {}, allows: () => false };
let standing = false;

function updateButtons() {
  const busy = postureOperation !== null || stopping || currentSocket !== null;
  for (const button of [startButton, standButton, lieDownButton, sitButton]) button.disabled = busy;
  stopButton.disabled = stopping;
  walkModeSelect.disabled = busy || !standing;
}

async function loadConfig() {
  try {
    const config = await (await fetch("/api/config")).json();
    document.getElementById("follow-mode").textContent = config.sim ? "シミュレーション" : "実機";
    simulating = config.sim;
    simHuman = config.sim_human === true;
    const simHint = document.getElementById("sim-hint");
    simHint.hidden = !simulating;
    if (simHuman) simHint.textContent = "クリックで人を移動";
    document.getElementById("sim-human-controls").hidden = !simHuman;
    map.classList.toggle("sim-drag", simulating);
    if (config.camera) startCamera(config.sim);
    if (config.watch) {
      watchLink.hidden = false;
      if (location.hash === WATCH_HASH) openWatch(false);   // 見守りを重ねたまま読み込み直した
    }
    if (config.voice) {
      document.getElementById("talk").hidden = false;
      if (voiceParts) {
        resumeListening();
        watchModel();
      } else {
        talkButton.disabled = true;   // マイクは使わない
        voiceStopEnabled.disabled = true;
        setTalk("idle", "声の操作を使えません");
        talkSub.textContent = "ページを読み込み直してください";
      }
    }
  } catch {
    document.getElementById("follow-mode").textContent = "接続なし";
  }
}

async function changePosture(path, pending, failure, { followAfter = false, settles = false } = {}) {
  if (postureOperation || stopping || currentSocket !== null) return;
  // 座る・伏せる（settles）は止める操作と同じに数える：その前に言い始めた「来て」では立たせない
  if (settles) startGate.stopped();
  const operation = { interrupted: false };
  postureOperation = operation;
  updateButtons();
  statusText.textContent = pending;
  try {
    const response = await fetch(path, { method: "POST" });
    const result = await response.json();
    if (operation.interrupted) return;
    statusText.textContent = result.message ?? failure;
    if (response.ok && followAfter) startFollow(true);
  } catch {
    if (!operation.interrupted) statusText.textContent = failure;
  } finally {
    postureOperation = null;
    updateButtons();
  }
}

// 追尾開始：伏せ・おすわりなら立たせてから、追尾を始める
startButton.addEventListener("click", () => changePosture("/api/stand", "立ち上がっています…", "立ち上がりを確認できませんでした",
  { followAfter: true }));
standButton.addEventListener("click", () => changePosture("/api/stand", "立ち上がっています…", "立ち上がりを確認できませんでした"));
lieDownButton.addEventListener("click", () => changePosture("/api/lie-down", "伏せています…", "伏せたことを確認できませんでした",
  { settles: true }));
sitButton.addEventListener("click", () => changePosture("/api/sit", "座っています…", "座ったことを確認できませんでした",
  { settles: true }));
walkModeSelect.addEventListener("change", () => {
  const mode = walkModeSelect.value;
  walkModeSelect.value = "";
  if (mode) changePosture(`/api/walk-mode/${mode}`, "歩行モードを切り替えています…", "歩行モードを確認できませんでした");
});

function startFollow(manual = false) {
  statusText.textContent = "確認中…";
  const socket = new WebSocket(`ws://${location.host}/ws/follow`);
  currentSocket = socket;
  updateButtons();
  let finished = false;

  socket.addEventListener("open", () => {
    if (currentSocket === socket) socket.send(manual ? "start-manual" : "start");
  });
  socket.addEventListener("message", (event) => {
    if (currentSocket !== socket) return;
    const status = JSON.parse(event.data);
    statusText.textContent = status.message;
    if (status.fall_paused) startGate.stopped();
    finished = !status.active;
    if (status.active) {
      setTimeout(() => {
        if (currentSocket === socket && socket.readyState === WebSocket.OPEN) {
          socket.send("continue");
        }
      }, 500);
    }
  });
  socket.addEventListener("close", () => {
    if (currentSocket !== socket) return;
    currentSocket = null;
    updateButtons();
    if (!finished) {
      statusText.textContent = "接続が切れ、Go2 の停止を確認できません。純正リモコンで非常停止してください。";
      closeWatch();   // 見守りを重ねていても、この知らせは隠さない
    }
  });
}

stopButton.addEventListener("click", async () => {
  startGate.stopped();
  const socket = currentSocket;
  currentSocket = null;
  if (postureOperation) postureOperation.interrupted = true;
  stopping = true;
  updateButtons();
  socket?.close();
  statusText.textContent = "止まって伏せています…";
  try {
    const response = await fetch("/api/rest", { method: "POST" });
    const result = await response.json();
    statusText.textContent = result.message;
  } catch {
    statusText.textContent = "Go2 の停止を確認できません。純正リモコンで非常停止してください。";
  } finally {
    stopping = false;
    updateButtons();
  }
});

window.addEventListener("pagehide", () => {
  startGate.stopped();
  currentSocket?.close();
});

// ---------------- 見守り（/watch）を、このページの上に重ねる ----------------
// 追尾は、このページの接続（/ws/follow）が続いている間だけ動く（ページを離れると上の pagehide で止まる）。
// なので「見守り」では別のページへ移らず、/watch をこのページの上いっぱいに重ねて、見た目だけを替える。
// 追尾・声の操作・倒れの確かめの声かけは、そのまま続く。戻るのは、/watch の「追尾に戻る」・Esc・ブラウザの戻る。
// 新しいタブで開いた /watch（中クリックなど）は、ふつうのページ（追尾は、このタブで続く）。
const watchLink = document.getElementById("watch-link");
const watchView = document.getElementById("watch-view");
const WATCH_HASH = "#watch";
const WATCH_URL = "/watch?embed=1";
const pageTitle = document.title;
let watchPushed = false;   // 重ねるときに履歴を 1 つ足したか（閉じるときは戻る）
// 重ねている /watch の <iframe>。開くたびに作り、閉じたら捨てる（見えない間は映像も記録も引かない）。
// 同じ <iframe> の src を替えると、その分ブラウザの履歴が増え、「戻る」が <iframe> の中だけを戻してしまう
let watchFrame = null;

function openWatch(push) {
  if (watchView.open) return;
  if (push && location.hash !== WATCH_HASH) {
    history.pushState({ watch: true }, "", WATCH_HASH);
    watchPushed = true;
  }
  watchFrame = document.createElement("iframe");
  watchFrame.className = "watch-frame";
  watchFrame.title = "見守り";
  watchFrame.src = WATCH_URL;
  watchView.replaceChildren(watchFrame);
  watchView.showModal();
  watchFrame.focus();
}

function closeWatch() {
  if (watchView.open) watchView.close();   // 後始末は close のところ（Esc で閉じたときも同じ）
}

watchLink.addEventListener("click", (event) => {
  if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;   // 新しいタブ・窓
  event.preventDefault();
  openWatch(true);
});

watchView.addEventListener("close", () => {
  watchView.replaceChildren();
  watchFrame = null;
  document.title = pageTitle;
  if (location.hash === WATCH_HASH) {
    if (watchPushed) history.back();
    else history.replaceState(history.state, "", location.pathname + location.search);
  }
  watchPushed = false;
  watchLink.focus();
});

window.addEventListener("popstate", () => {
  if (location.hash === WATCH_HASH) openWatch(false);   // 進む
  else {
    watchPushed = false;   // もう戻ってある
    closeWatch();
  }
});

// 重ねた /watch から：閉じて追尾のページに戻る・タブの名前（知らせのときは【お知らせ】）
window.addEventListener("message", (event) => {
  if (event.origin !== location.origin || !watchFrame || event.source !== watchFrame.contentWindow) return;
  const data = event.data || {};
  if (data.type === "watch:close") closeWatch();
  else if (data.type === "watch:title" && watchView.open) document.title = String(data.title || pageTitle);
});

// ---------------- 声で操作する（話すだけで聞き取る） ----------------
// マイクの音の大きさで話し始めと終わりを見つけ（follow_voice.js の VoiceSegmenter）、その区間を WAV にして
// /api/voice へ送る。サーバーが書き起こし、止める言葉なら追尾を止めて座らせ、始める言葉なら立たせる。
// 追尾はこのページが始める（区間を録り始めてから止めていなければ）。送るのは 1 つずつ、話した順
// （待たせるのは新しい 3 つまで）。音声認識のモデルが使えるかは GET /api/voice/state で見続け、
// 使えるまではマイクの欄を「聞き取り中」にしない。
const talk = document.getElementById("talk");
const talkButton = document.getElementById("talk-button");
const talkTitle = document.getElementById("talk-title");
const talkSub = document.getElementById("talk-sub");
const voiceStopEnabled = document.getElementById("voice-stop-enabled");
voiceStopEnabled.checked = true;
try { voiceStopEnabled.checked = localStorage.getItem("follow-voice-stop") !== "off"; } catch {}
voiceStopEnabled.addEventListener("change", () => {
  try { localStorage.setItem("follow-voice-stop", voiceStopEnabled.checked ? "on" : "off"); } catch {}
});
const voice = {
  context: null, stream: null, node: null, on: false,
  segmenter: null, queue: null, ticket: 0, speaking: false, busy: false,
  model: null,   // 音声認識のモデル："loading"・"ready"・"failed"（まだ分からなければ null）
};
const MODEL_EVERY_MS = 2000;          // モデルが使えるまで、これごとに見る
const MODEL_READY_EVERY_MS = 10000;   // 使えるようになってからも、これごとに見る（PC を起動し直すと読み直す）
let modelTimer = null;                // 次に見るタイマー（見ている間は null）

function setTalk(state, title) {
  talk.dataset.state = state;
  talkTitle.textContent = title;
}

// マイクの欄：認識中・話している・聞き取りの様子（モデルが使えるまでは、その様子）
function showTalk() {
  talk.dataset.model = voice.model ?? "loading";
  if (voice.busy) setTalk("thinking", "認識中");
  else if (voice.speaking) setTalk("recording", "聞いています");
  else setTalk("idle", voiceParts.micTitle(voice.on, voice.model));
}

async function startListening() {
  if (voice.on) return;
  if (!navigator.mediaDevices || !window.AudioWorkletNode) {
    setTalk("idle", "マイク非対応");
    return;
  }
  try {
    voice.stream ??= await navigator.mediaDevices.getUserMedia(
      { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    if (!voice.context) {
      voice.context = new AudioContext();
      await voice.context.audioWorklet.addModule("/static/voice-worklet.js");
      voice.node = new AudioWorkletNode(voice.context, "capture");
      voice.node.port.onmessage = (e) => onAudio(e.data);
      voice.context.createMediaStreamSource(voice.stream).connect(voice.node);
      const rate = voice.context.sampleRate;
      voice.segmenter = new voiceParts.VoiceSegmenter({
        sampleRate: rate,
        onStart: () => { voice.ticket = startGate.ticket(); },
        onSegment: (chunks) => voice.queue.push({ blob: voiceParts.wavBlob(chunks, rate), ticket: voice.ticket }),
      });
      voice.queue = new voiceParts.VoiceQueue(sendSegment, {
        onIdle: () => {
          voice.busy = false;
          showTalk();
        },
      });
    }
    await voice.context.resume();
    if (voice.context.state !== "running") {
      setTalk("idle", "クリックで開始");
      return;
    }
    voice.on = true;
    try { localStorage.setItem("follow-listen", "on"); } catch {}
    talkButton.setAttribute("aria-pressed", "true");
    showTalk();
  } catch {
    setTalk("idle", "マイク未許可");
  }
}

function stopListening() {
  voice.on = false;
  voice.speaking = false;
  voice.segmenter?.reset();
  voice.context?.suspend();
  try { localStorage.setItem("follow-listen", "off"); } catch {}
  talkButton.setAttribute("aria-pressed", "false");
  showTalk();
}

function onAudio(samples) {
  if (!voice.on) return;
  voice.segmenter.push(samples);
  if (voice.segmenter.speaking !== voice.speaking) {
    voice.speaking = voice.segmenter.speaking;
    showTalk();
  }
}

// 区間 1 つを送り、答えからすることをする（VoiceQueue が 1 つずつ呼ぶ）。区間を録り始めてから止めていたら、
// サーバーにもそう伝え（after_stop）、「来て」でも立たせない・追尾を始めない。
async function sendSegment({ blob, ticket }) {
  voice.busy = true;
  showTalk();
  try {
    const options = [];
    if (!startGate.allows(ticket)) options.push("after_stop=1");
    if (!voiceStopEnabled.checked) options.push("voice_stop=0");
    const url = options.length ? `/api/voice?${options.join("&")}` : "/api/voice";
    const response = await fetch(url, { method: "POST", body: blob });
    const result = await response.json();
    if (result.model) answeredModel(result.model);
    if (result.intent === "stop") startGate.stopped();
    if (result.intent) {
      talkSub.textContent = `「${result.text}」`;
      statusText.textContent = result.message;
      if (response.ok && result.intent === "come" && startGate.allows(ticket) && currentSocket === null && !stopping
          && !postureOperation) {
        startFollow();
      }
    } else if (result.text) {
      talkSub.textContent = `「${result.text}」（指示なし）`;
    } else if (result.model || !response.ok) {
      // 文字にできなかった（モデルの読み込み中など）・音声が長すぎる
      talkSub.textContent = result.message ?? `送れませんでした（${response.status}）`;
    }
  } catch {
    talkSub.textContent = "送信できません";
  } finally {
    updateButtons();
  }
}

// 音声認識のモデルが使えるか（GET /api/voice/state）を見て、マイクの欄に出す。使えるまでは 2 秒ごと、
// 使えるようになってからも 10 秒ごとに見る（追尾のページを起動し直すと、PC はモデルを読み直す。
// 開いたままのページを「聞き取り中」のままにしない）。届かなければ、そのままで次にもう一度見る。
async function watchModel() {
  modelTimer = null;
  try {
    const response = await fetch("/api/voice/state", { signal: AbortSignal.timeout(1500) });
    if (response.ok) {
      voice.model = (await response.json()).state;
      showTalk();
    }
  } catch {}
  modelTimer = setTimeout(watchModel, voice.model === "ready" ? MODEL_READY_EVERY_MS : MODEL_EVERY_MS);
}

// 声の答えから、モデルの様子が分かった（まだ・もう使えないなど）。すぐ欄を変え、使えないなら
// 10 秒を待たずに 2 秒後に見る（見ている最中なら、見終わったときに決める）
function answeredModel(state) {
  voice.model = state;
  showTalk();
  if (state === "ready" || modelTimer === null) return;
  clearTimeout(modelTimer);
  modelTimer = setTimeout(watchModel, MODEL_EVERY_MS);
}

talkButton.addEventListener("click", () => {
  if (voiceParts) voice.on ? stopListening() : startListening();
});

// 前回聞き取っていたなら、また始める。ブラウザが音を止めていれば、最初のクリックで始める。
function resumeListening() {
  let wanted = false;
  try { wanted = localStorage.getItem("follow-listen") !== "off"; } catch {}
  if (!wanted || talk.hidden) return;
  startListening();
  const once = () => { if (!voice.on) startListening(); };
  window.addEventListener("pointerdown", once, { once: true });
  window.addEventListener("keydown", once, { once: true });
}

const map = document.getElementById("follow-map");
const followSettingsForm = document.getElementById("follow-settings");
const followSettingsFields = document.getElementById("follow-fields");
const followSettingsStatus = document.getElementById("follow-settings-status");
const followSettingsDetails = followSettingsForm.closest("details");
let followDefaults = null;

function decimalPlaces(value) {
  const [mantissa, exponent = "0"] = String(value).split("e");
  return Math.max(0, Math.min(100, (mantissa.split(".")[1]?.length ?? 0) - Number(exponent)));
}

function addNumberControls(input, getDefault) {
  const label = input.closest("label");
  const field = document.createElement("div");
  field.className = "fnumber-field";
  label.before(field);
  field.append(label);
  const controls = document.createElement("div");
  controls.className = "fnumber-controls";
  const name = label.textContent.trim();

  function adjust(direction) {
    const initial = getDefault();
    const current = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : initial;
    const places = decimalPlaces(initial);
    const precision = Math.max(places, decimalPlaces(current));
    const next = Number((current + direction * 10 ** -places).toFixed(precision));
    const min = input.min === "" ? -Infinity : Number(input.min);
    const max = input.max === "" ? Infinity : Number(input.max);
    if (Number.isFinite(next)) input.value = Math.max(min, Math.min(max, next));
  }

  for (const [direction, symbol, action] of [[1, "▲", "増やす"], [-1, "▼", "減らす"]]) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = symbol;
    button.setAttribute("aria-label", `${name}を${action}`);
    button.addEventListener("click", () => adjust(direction));
    controls.append(button);
  }
  field.append(controls);
  input.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    adjust(event.key === "ArrowUp" ? 1 : -1);
  });
}

function fillFollowSettings(settings) {
  const mode = followSettingsForm.elements.namedItem("mode");
  mode.value = settings.mode;
  document.getElementById("follow-setting-mode").textContent = mode.selectedOptions[0]?.textContent ?? "";
  for (const group of ["walk", "side"]) {
    for (const [name, value] of Object.entries(settings[group])) {
      followSettingsForm.elements.namedItem(`${group}.${name}`).value = value;
    }
  }
}

followSettingsDetails.addEventListener("toggle", async () => {
  if (!followSettingsDetails.open || followDefaults) return;
  try {
    const response = await fetch("/api/follow-settings", { cache: "no-store", signal: AbortSignal.timeout(3000) });
    if (!response.ok) throw new Error(response.status);
    const data = await response.json();
    const panels = data.fields.map(([title, group, fields]) => {
      const panel = document.createElement("section");
      const heading = document.createElement("h3");
      heading.textContent = title;
      const inputs = document.createElement("div");
      inputs.className = "ffollow-inputs";
      for (const [name, text, unit, min, max] of fields) {
        const label = document.createElement("label");
        label.textContent = `${text} (${unit})`;
        const input = document.createElement("input");
        Object.assign(input, { type: "number", name: `${group}.${name}`, min, step: "any", required: true });
        if (max != null) input.max = max;
        label.append(input);
        inputs.append(label);
        addNumberControls(input, () => followDefaults[group][name]);
      }
      panel.append(heading, inputs);
      return panel;
    });
    document.getElementById("follow-setting-groups").replaceChildren(...panels);
    fillFollowSettings(data.settings);
    followDefaults = data.defaults;
    followSettingsFields.disabled = false;
    followSettingsStatus.textContent = "";
  } catch {
    followSettingsStatus.textContent = "設定を読み込めませんでした。閉じて開き直すと再試行します。";
  }
});

async function applyFollowSettings(settings, saveDefault = false) {
  followSettingsFields.disabled = true;
  followSettingsStatus.textContent = saveDefault ? "保存中…" : "適用中…";
  try {
    const response = await fetch(saveDefault ? "/api/follow-settings?save_default=true" : "/api/follow-settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings), signal: AbortSignal.timeout(3000),
    });
    const result = await response.json();
    if (response.ok) {
      fillFollowSettings(result);
      if (saveDefault) followDefaults = result;
      followSettingsStatus.textContent = saveDefault ? "初期値として保存しました。再起動後も使います。"
        : "適用しました。次の追尾から使います。";
    } else {
      followSettingsStatus.textContent = typeof result.detail === "string" ? result.detail : "設定の値を確認してください。";
    }
  } catch {
    followSettingsStatus.textContent = saveDefault ? "設定の保存を確認できませんでした。" : "設定の適用を確認できませんでした。";
  } finally {
    followSettingsFields.disabled = false;
  }
}

followSettingsForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const settings = { mode: followSettingsForm.elements.namedItem("mode").value, walk: {}, side: {} };
  for (const input of followSettingsFields.querySelectorAll("input")) {
    const [group, name] = input.name.split(".");
    settings[group][name] = input.valueAsNumber;
  }
  applyFollowSettings(settings, event.submitter?.value === "save-default");
});
document.getElementById("follow-defaults").addEventListener("click", () => applyFollowSettings(followDefaults));
const uwbRelative = document.getElementById("uwb-relative");
const go2Position = document.getElementById("go2-position");
const uwbPosition = document.getElementById("uwb-position");
const xy = ([x, y]) => `${x.toFixed(2)}, ${y.toFixed(2)}`;
const degrees = (radians) => Math.round(radians * 180 / Math.PI);

// 最後に描いた地図の座標変換（シミュレーションでクリック位置をオドメトリ座標に直す）
let view = null;

function prepareCanvas(canvas) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return null;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.round(w * ratio), height = Math.round(h * ratio);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const ctx = canvas.getContext("2d");
  const css = getComputedStyle(canvas);
  const color = (name) => css.getPropertyValue(name).trim();
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.font = `12px ${color("--font")}`;
  return { ctx, color, w, h };
}

function drawPositions(go2, target, simTag, heading, goal, obstacles) {
  const canvas = prepareCanvas(map);
  if (!canvas) return;
  const { ctx, color, w, h } = canvas;
  if (!go2) {
    view = null;
    ctx.fillStyle = color("--muted");
    ctx.fillText("Go2 の位置を待っています", 16, 26);
    return;
  }

  const [gx, gy, yaw] = go2;
  const [tx, ty] = target ?? go2;
  let scale, cx, cy;
  if (simulating) {
    // クリックで動かせるよう、Go2 を中心に半径 4 m 以上を見せる。見えている範囲に置いた
    // リモコンでは縮尺を変えず（点がクリックした所に出る）、はみ出したときだけ広げる。
    scale = Math.min(w - 32, h - 32) / 8;
    for (const [x, y] of [target, simTag].filter(Boolean)) {
      scale = Math.min(scale, (w / 2 - 8) / Math.max(0.01, Math.abs(x - gx)),
                              (h / 2 - 8) / Math.max(0.01, Math.abs(y - gy)));
    }
    cx = gx;
    cy = gy;
  } else {
    scale = Math.min(75, (w - 64) / Math.max(1, Math.abs(tx - gx)),
                         (h - 64) / Math.max(1, Math.abs(ty - gy)));
    cx = (gx + tx) / 2;
    cy = (gy + ty) / 2;
  }
  view = { w, h, scale, cx, cy };
  const point = (x, y) => [w / 2 + (x - cx) * scale, h / 2 - (y - cy) * scale];
  const origin = point(gx, gy);
  const tag = point(tx, ty);

  if (obstacles?.cells?.length) {
    // 回避判定と同じマスを機体座標から地図座標に戻して塗る。
    const c = Math.cos(yaw), s = Math.sin(yaw);
    const size = Math.max(2, obstacles.cell_size * scale);
    ctx.save();
    ctx.fillStyle = color("--stop");
    ctx.globalAlpha = 0.85;
    ctx.beginPath();
    for (const [x, y] of obstacles.cells) {
      const [px, py] = point(gx + c * x - s * y, gy + s * x + c * y);
      ctx.rect(px - size / 2, py - size / 2, size, size);
    }
    ctx.fill();
    ctx.restore();
  }

  // 追尾中に進もうとしている向き
  if (heading != null) {
    const len = Math.max(36, scale);
    const [ox, oy] = origin;
    const ex = ox + len * Math.cos(heading), ey = oy - len * Math.sin(heading);
    ctx.strokeStyle = ctx.fillStyle = color("--ok");
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(ox, oy);
    ctx.lineTo(ex, ey);
    ctx.stroke();
    ctx.lineWidth = 1;
    ctx.save();
    ctx.translate(ex, ey);
    ctx.rotate(-heading);
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(-9, 5);
    ctx.lineTo(-9, -5);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  if (target) {
    ctx.strokeStyle = color("--accent-text");
    ctx.setLineDash([5, 5]);
    ctx.beginPath();
    ctx.moveTo(...origin);
    ctx.lineTo(...tag);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // 追尾中に並ぼうとしている人の横の位置
  if (goal) {
    const [qx, qy] = point(...goal);
    ctx.strokeStyle = color("--ok");
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(qx - 7, qy - 7);
    ctx.lineTo(qx + 7, qy + 7);
    ctx.moveTo(qx + 7, qy - 7);
    ctx.lineTo(qx - 7, qy + 7);
    ctx.stroke();
    ctx.lineWidth = 1;
  }

  ctx.save();
  ctx.translate(...origin);
  ctx.rotate(-yaw);
  ctx.fillStyle = color("--robot");
  ctx.beginPath();
  ctx.moveTo(14, 0);
  ctx.lineTo(-8, 9);
  ctx.lineTo(-4, 0);
  ctx.lineTo(-8, -9);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
  ctx.fillStyle = color("--robot");
  ctx.fillText("Go2", origin[0] - 12, origin[1] - 16);

  if (simTag) {
    const [px, py] = point(...simTag);
    ctx.strokeStyle = color("--muted");
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(px, py, 8, 0, 2 * Math.PI);
    ctx.stroke();
    ctx.lineWidth = 1;
    if (simHuman) {
      ctx.fillStyle = color("--muted");
      ctx.fillText("人", px + 10, py - 7);
    }
  }

  if (target) {
    ctx.fillStyle = color("--accent-text");
    ctx.beginPath();
    ctx.arc(...tag, 5, 0, 2 * Math.PI);
    ctx.fill();
    ctx.fillText("リモコン", tag[0] - 24, tag[1] + 24);
  }

  const ruler = Math.max(1, Math.round(50 / scale));
  ctx.strokeStyle = ctx.fillStyle = color("--muted");
  ctx.beginPath();
  ctx.moveTo(16, h - 15);
  ctx.lineTo(16 + ruler * scale, h - 15);
  ctx.stroke();
  ctx.fillText(`${ruler} m`, 16, h - 22);
}

const lidarMap = document.getElementById("lidar-map");
const lidarRange = document.getElementById("lidar-range");
const lidarStatus = document.getElementById("lidar-status");
const lidarCount = document.getElementById("lidar-count");
const lidarNearest = document.getElementById("lidar-nearest");
const lidarClearance = document.getElementById("lidar-clearance");
const lidarHeight = document.getElementById("lidar-height");
const lidarViewSelect = document.getElementById("lidar-view");
const lidarEnabled = document.getElementById("lidar-enabled");
const lidarForm = document.getElementById("lidar-settings");
const lidarFields = document.getElementById("lidar-fields");
const lidarSettingsStatus = document.getElementById("lidar-settings-status");
let lidarDefaults = null;
let latestObstacles = null;

function fillLidarSettings(settings) {
  for (const [name, value] of Object.entries(settings)) {
    const input = lidarForm.elements.namedItem(name);
    if (input.type === "checkbox") input.checked = value;
    else input.value = value;
  }
}

const lidarDetails = lidarForm.closest("details");
lidarDetails.addEventListener("toggle", async () => {
  if (!lidarDetails.open || lidarDefaults) return;
  try {
    const response = await fetch("/api/lidar-settings", { cache: "no-store", signal: AbortSignal.timeout(3000) });
    if (!response.ok) throw new Error(response.status);
    const data = await response.json();
    fillLidarSettings(data.settings);
    lidarDefaults = data.defaults;
    for (const input of lidarFields.querySelectorAll('input[type="number"]')) {
      addNumberControls(input, () => lidarDefaults[input.name]);
    }
    lidarFields.disabled = false;
    lidarSettingsStatus.textContent = "";
  } catch {
    lidarSettingsStatus.textContent = "設定を読み込めませんでした。閉じて開き直すと再試行します。";
  }
});

async function applyLidarSettings(settings, saveDefault = false) {
  lidarFields.disabled = true;
  lidarSettingsStatus.textContent = saveDefault ? "保存中…" : "適用中…";
  try {
    const response = await fetch(saveDefault ? "/api/lidar-settings?save_default=true" : "/api/lidar-settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings), signal: AbortSignal.timeout(3000),
    });
    const result = await response.json();
    if (!response.ok) {
      lidarSettingsStatus.textContent = typeof result.detail === "string" ? result.detail : "設定の値を確認してください。";
      return;
    }
    fillLidarSettings(result);
    if (saveDefault) lidarDefaults = result;
    lidarSettingsStatus.textContent = saveDefault ? "初期値として保存しました。再起動後も使います。"
      : "適用しました。次の点群から反映します。";
  } catch {
    lidarSettingsStatus.textContent = saveDefault ? "設定の保存を確認できませんでした。" : "設定の適用を確認できませんでした。";
  } finally {
    lidarFields.disabled = false;
  }
}

lidarForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const settings = {};
  for (const input of lidarFields.querySelectorAll("input")) {
    settings[input.name] = input.type === "checkbox" ? input.checked : input.valueAsNumber;
  }
  applyLidarSettings(settings, event.submitter?.value === "save-default");
});
document.getElementById("lidar-defaults").addEventListener("click", () => applyLidarSettings(lidarDefaults));
const direction = (radians) => {
  const angle = degrees(radians);
  return Math.abs(angle) <= 10 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`;
};

// 3D 表示：機体座標（x 前・y 左・z 上、胴の中心が 0）を透視投影で描く。ドラッグで視点を回す。
const VIEWS = {
  oblique: { az: 0, el: 35 },   // 斜め後ろ上から
  top: { az: 0, el: 89 },       // 真上から（前が上）
  side: { az: 90, el: 8 },      // 右横から（前が右）
};
let lidarView = { ...VIEWS.oblique };
const BODY = { x: 0.35, y: 0.15, z0: -0.10, z1: 0.10 };   // 表示用の Go2 の胴（おおよそ）[m]

function heightColor(t, alpha) {
  // 低い = 青、高い = 橙。t は 0〜1
  const hue = 215 - 190 * Math.min(1, Math.max(0, t));
  return `hsla(${hue}, 80%, 52%, ${alpha})`;
}

function lidarCamera(w, h, range) {
  const az = lidarView.az * Math.PI / 180, el = lidarView.el * Math.PI / 180;
  const dist = range * 3;
  const target = [0, 0, 0];
  const cam = [-dist * Math.cos(el) * Math.cos(az), -dist * Math.cos(el) * Math.sin(az), dist * Math.sin(el)];
  const f = [-cam[0] / dist, -cam[1] / dist, -cam[2] / dist];
  // 右 = f × 上（真上から見るときも決まるよう、上は z と前の混ぜ合わせ）
  let r = [f[1], -f[0], 0];
  let rn = Math.hypot(r[0], r[1]);
  if (rn < 1e-6) { r = [Math.sin(az), -Math.cos(az), 0]; rn = 1; }
  r = [r[0] / rn, r[1] / rn, 0];
  const u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]];
  const focal = Math.min(w, h) * 0.42 * dist / range;
  const cx = w / 2, cy = h / 2;
  return ([x, y, z]) => {
    const d = [x - cam[0] - target[0], y - cam[1] - target[1], z - cam[2] - target[2]];
    const depth = d[0] * f[0] + d[1] * f[1] + d[2] * f[2];
    if (depth < 0.05) return null;
    const sx = d[0] * r[0] + d[1] * r[1] + d[2] * r[2];
    const sy = d[0] * u[0] + d[1] * u[1] + d[2] * u[2];
    return { x: cx + focal * sx / depth, y: cy - focal * sy / depth, depth, size: focal / depth };
  };
}

function drawLidar(obstacles) {
  const canvas = prepareCanvas(lidarMap);
  if (!canvas) return;
  const { ctx, color, w, h } = canvas;
  const range = Number(lidarRange.value);
  const project = lidarCamera(w, h, range);
  const [bandLow, bandHigh] = obstacles?.band ?? [-0.25, 0.40];
  const floor = bandLow;   // 目盛りの円は表示する高さの下限に描く
  const ringStep = range / 2;

  const line = (points) => {
    let started = false;
    ctx.beginPath();
    for (const p of points) {
      const s = project(p);
      if (!s) { started = false; continue; }
      if (started) ctx.lineTo(s.x, s.y); else ctx.moveTo(s.x, s.y);
      started = true;
    }
    ctx.stroke();
  };
  const ring = (radius) => Array.from({ length: 73 }, (_, i) => {
    const a = i / 72 * 2 * Math.PI;
    return [radius * Math.cos(a), radius * Math.sin(a), floor];
  });
  const label = (text, p) => {
    const s = project(p);
    if (s) ctx.fillText(text, s.x, s.y + 4);
  };

  // 目盛り（床側の円と十字）
  ctx.strokeStyle = color("--line-strong");
  ctx.lineWidth = 1;
  line([[-range, 0, floor], [range, 0, floor]]);
  line([[0, -range, floor], [0, range, floor]]);
  ctx.setLineDash([3, 4]);
  line(ring(ringStep));
  line(ring(range));
  ctx.setLineDash([]);

  // 点群と同じ視点で、回避判定に使うマスを下限の高さに描く。
  ctx.fillStyle = color("--stop");
  ctx.globalAlpha = 0.7;
  ctx.beginPath();
  const halfCell = (obstacles?.cell_size ?? 0) / 2;
  for (const [x, y] of obstacles?.cells ?? []) {
    if (Math.hypot(x, y) > range) continue;
    const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([dx, dy]) =>
      project([x + dx * halfCell, y + dy * halfCell, floor]));
    if (corners.some((p) => !p)) continue;
    ctx.moveTo(corners[0].x, corners[0].y);
    for (const p of corners.slice(1)) ctx.lineTo(p.x, p.y);
    ctx.closePath();
  }
  ctx.fill();
  ctx.globalAlpha = 1;

  // 点：奥から手前の順に描く。障害物の判定より上の点は薄くする
  const points = [];
  let count = 0, zLow = Infinity, zHigh = -Infinity;
  for (const [x, y, z] of obstacles?.points ?? []) {
    if (Math.hypot(x, y) > range) continue;
    const s = project([x, y, z]);
    count++;
    zLow = Math.min(zLow, z);
    zHigh = Math.max(zHigh, z);
    if (s) points.push({ s, z });
  }
  points.sort((a, b) => b.s.depth - a.s.depth);
  const topZ = Math.max(bandHigh + 0.05, zHigh);
  const robot = project([0, 0, 0]);
  const drawPoint = ({ s, z }) => {
    const t = (z - bandLow) / (topZ - bandLow);
    ctx.fillStyle = heightColor(t, z > bandHigh ? 0.35 : 0.95);
    const size = Math.min(6, Math.max(2, s.size * 0.03));
    ctx.fillRect(s.x - size / 2, s.y - size / 2, size, size);
  };
  let i = 0;
  for (; i < points.length && robot && points[i].s.depth > robot.depth; i++) drawPoint(points[i]);
  drawGo2(ctx, color, project);
  for (; i < points.length; i++) drawPoint(points[i]);

  lidarCount.textContent = obstacles ? count.toLocaleString("ja-JP") : "—";
  lidarHeight.textContent = count ? `${zLow.toFixed(2)} 〜 ${zHigh.toFixed(2)} m` : "—";

  ctx.fillStyle = color("--muted");
  ctx.textAlign = "center";
  ctx.font = `12px ${color("--font")}`;
  label("前", [range * 1.12, 0, floor]);
  label("後", [-range * 1.12, 0, floor]);
  label("左", [0, range * 1.12, floor]);
  label("右", [0, -range * 1.12, floor]);
  label(`${ringStep} m`, [ringStep * Math.SQRT1_2, -ringStep * Math.SQRT1_2, floor]);
  ctx.textAlign = "start";
  drawHeightLegend(ctx, color, w, h, bandLow, bandHigh, topZ);
}

function drawGo2(ctx, color, project) {
  const { x, y, z0, z1 } = BODY;
  const c = [[x, y, z0], [x, -y, z0], [-x, -y, z0], [-x, y, z0], [x, y, z1], [x, -y, z1], [-x, -y, z1], [-x, y, z1]];
  const s = c.map(project);
  if (s.some((p) => !p)) return;
  const faces = [[4, 5, 6, 7], [0, 1, 5, 4], [3, 2, 6, 7], [0, 3, 7, 4], [1, 2, 6, 5]];
  ctx.fillStyle = color("--robot");
  ctx.strokeStyle = color("--robot");
  ctx.globalAlpha = 0.25;
  for (const face of faces) {
    ctx.beginPath();
    face.forEach((k, j) => (j ? ctx.lineTo(s[k].x, s[k].y) : ctx.moveTo(s[k].x, s[k].y)));
    ctx.closePath();
    ctx.fill();
  }
  ctx.globalAlpha = 1;
  for (const [a, b] of [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]]) {
    ctx.beginPath();
    ctx.moveTo(s[a].x, s[a].y);
    ctx.lineTo(s[b].x, s[b].y);
    ctx.stroke();
  }
  // 前を示す矢印（胴の上）
  const tail = project([x - 0.1, 0, z1]), tip = project([x + 0.25, 0, z1]);
  if (tail && tip) {
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(tail.x, tail.y);
    ctx.lineTo(tip.x, tip.y);
    ctx.stroke();
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(tip.x, tip.y, 3, 0, 2 * Math.PI);
    ctx.fill();
  }
}

function drawHeightLegend(ctx, color, w, h, low, band, top) {
  const x = w - 22, y0 = 32, y1 = Math.min(h - 10, 150);
  const at = (z) => y1 - (z - low) / (top - low) * (y1 - y0);
  for (let y = y0; y <= y1; y++) {
    const z = low + (y1 - y) / (y1 - y0) * (top - low);
    ctx.fillStyle = heightColor((z - low) / (top - low), z > band ? 0.35 : 0.95);
    ctx.fillRect(x, y, 8, 1);
  }
  ctx.fillStyle = color("--muted");
  ctx.textAlign = "right";
  ctx.font = `11px ${color("--font")}`;
  ctx.fillText(`${top.toFixed(2)}`, x - 4, y0 + 8);
  ctx.fillText(`${band.toFixed(2)}`, x - 4, at(band) + 4);
  ctx.fillText(`${low.toFixed(2)}`, x - 4, y1 + 4);
  ctx.fillText("高さ m", x + 10, 18);
  ctx.textAlign = "start";
}

// ドラッグで回す（左右 = 向き、上下 = 見下ろす角度）
let orbiting = null;
lidarMap.addEventListener("pointerdown", (event) => {
  orbiting = { x: event.clientX, y: event.clientY };
  lidarMap.setPointerCapture(event.pointerId);
});
lidarMap.addEventListener("pointermove", (event) => {
  if (!orbiting) return;
  lidarView.az -= (event.clientX - orbiting.x) * 0.4;
  lidarView.el = Math.min(89, Math.max(2, lidarView.el + (event.clientY - orbiting.y) * 0.4));
  orbiting = { x: event.clientX, y: event.clientY };
  lidarViewSelect.value = "";
  drawLidar(latestObstacles);
});
const endOrbit = () => { orbiting = null; };
lidarMap.addEventListener("pointerup", endOrbit);
lidarMap.addEventListener("pointercancel", endOrbit);
lidarViewSelect.addEventListener("change", () => {
  const preset = VIEWS[lidarViewSelect.value];
  if (preset) lidarView = { ...preset };
  drawLidar(latestObstacles);
});

function renderLidar(obstacles, disconnected) {
  latestObstacles = disconnected ? null : obstacles;
  const cloud = latestObstacles;
  const status = disconnected ? "通信断" : cloud
    ? (cloud.nearest != null ? "受信中・障害物マスあり" : "受信中・障害物マスなし")
    : "点群を受信していません";
  if (lidarStatus.textContent !== status) lidarStatus.textContent = status;
  lidarNearest.textContent = cloud?.nearest == null ? "—"
    : `${cloud.nearest.toFixed(2)} m ${direction(cloud.nearest_bearing)}`;
  lidarClearance.textContent = !cloud ? "—" : cloud.front_free == null
    ? "検知点なし" : `${cloud.front_free.toFixed(2)} m`;
  drawLidar(cloud);
}

lidarRange.addEventListener("change", () => drawLidar(latestObstacles));

function renderPositions(data, disconnected = false) {
  const walkState = disconnected ? null : data.walk_state;
  standing = walkState?.standing === true;
  walkStateLabel.textContent = walkState
    ? `${walkState.label ?? "歩行状態不明"} (${walkState.code})`
    : (disconnected ? "通信断" : "受信待ち");
  updateButtons();
  const { go2 = null, uwb = null, sim_tag: simTag = null, obstacles = null, heading = null, goal = null } = data;
  lidarEnabled.textContent = data.lidar_enabled == null ? "—" : data.lidar_enabled ? "PC 回避 ON" : "PC 回避 OFF";
  renderLidar(obstacles, disconnected);
  const target = uwb?.position ?? null;
  go2Position.textContent = go2 ? `${xy(go2)} m ・ ${degrees(go2[2])}°` : "未受信";
  uwbPosition.textContent = target ? `${xy(target)} m` : "—";
  const angle = uwb?.bearing != null ? degrees(uwb.bearing) : 0;
  uwbRelative.textContent = disconnected ? "通信断"
    : uwb?.distance != null
      ? `${uwb.distance.toFixed(1)} m ${Math.abs(angle) <= 5 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`}`
    : uwb?.error ? `エラー ${uwb.error}` : "測位なし";
  const goalGap = go2 && goal ? Math.hypot(go2[0] - goal[0], go2[1] - goal[1]) : null;
  for (const [id, value, unit] of [
    ["go2-speed", data.go2_speed, "m/s"], ["human-speed", data.sim_tag_speed, "m/s"], ["goal-gap", goalGap, "m"],
  ]) {
    const visible = !disconnected && Number.isFinite(value);
    document.getElementById(`${id}-fact`).hidden = !visible;
    document.getElementById(id).textContent = visible ? `${value.toFixed(2)} ${unit}` : "—";
  }
  drawPositions(go2, target, simTag, heading, goal, disconnected ? null : obstacles);
}

// シミュレーション：地図のクリック・ドラッグでにせ UWB リモコンを動かす（送るのは 10 Hz まで）
let dragging = false, lastSent = -Infinity;
const humanMode = document.getElementById("sim-human-mode");
const humanSpeed = document.getElementById("sim-human-speed");
addNumberControls(humanSpeed, () => Number(humanSpeed.defaultValue));
const humanStatus = document.getElementById("sim-human-status");
let humanRequest = 0;

async function sendHumanCommand(command) {
  const id = ++humanRequest;
  try {
    const response = await fetch("/api/sim/human", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(command),
    });
    const result = await response.json();
    if (id !== humanRequest) return;
    const labels = {
      walk: "人の行き先を送りました",
      circle: "周回コースを送りました。人は円周まで歩いてから周回します。",
      place: "人の移動先を送りました",
      stop: "人に停止を送りました",
    };
    humanStatus.textContent = response.ok ? labels[command.cmd] : result.message;
  } catch {
    if (id === humanRequest) humanStatus.textContent = "人の操作を送れませんでした";
  }
}

document.getElementById("sim-human-stop").addEventListener("click", () => sendHumanCommand({cmd: "stop"}));

function placeAt(event) {
  if (!simulating || !view) return;
  const rect = map.getBoundingClientRect();
  const px = event.clientX - rect.left, py = event.clientY - rect.top;
  const position = { x: view.cx + (px - view.w / 2) / view.scale, y: view.cy - (py - view.h / 2) / view.scale };
  const now = performance.now();
  if (now - lastSent < 100) return;
  lastSent = now;
  if (simHuman) {
    const cmd = humanMode.value;
    if (cmd !== "place" && !humanSpeed.reportValidity()) return;
    sendHumanCommand({ cmd, ...position, speed: humanSpeed.valueAsNumber });
    return;
  }
  fetch("/api/sim/uwb", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(position) })
    .catch(() => { statusText.textContent = "リモコンの位置を送れませんでした"; });
}

map.addEventListener("pointerdown", (event) => {
  if (!simulating) return;
  dragging = true;
  map.setPointerCapture(event.pointerId);
  if (!simHuman || humanMode.value === "place") placeAt(event);
});
map.addEventListener("pointermove", (event) => {
  if (dragging && (!simHuman || humanMode.value === "place")) placeAt(event);
});
const endDrag = (event) => {
  if (!dragging) return;
  dragging = false;
  lastSent = -Infinity;
  placeAt(event);   // 離した位置を必ず送る
};
map.addEventListener("pointerup", endDrag);
map.addEventListener("pointercancel", () => { dragging = false; });

async function updatePositions() {
  try {
    const response = await fetch("/api/position", { signal: AbortSignal.timeout(1500) });
    if (!response.ok) throw new Error(response.status);
    renderPositions(await response.json());
  } catch {
    renderPositions({}, true);
  } finally {
    setTimeout(updatePositions, 250);
  }
}

// 前のカメラ：最新の 1 枚を 5 回/秒まで取りに行く（タブが隠れている間は休む）
const cameraView = document.getElementById("camera-view");
const cameraEmpty = document.getElementById("camera-empty");
const cameraDetections = document.getElementById("camera-detections");
const cameraDetectionStatus = document.getElementById("camera-detection-status");
let cameraUrl = null;

function renderCameraDetections(data) {
  cameraDetections.replaceChildren();
  cameraDetections.toggleAttribute("hidden", !data?.boxes.length);
  cameraDetectionStatus.hidden = !data;
  if (!data) return;
  const labels = {
    idle: "近距離で人物検出", pending: "映像を確認中", no_match: data.boxes.length ? "追尾相手を特定できず" : "人物未検出",
    checking: "追尾相手：動きを確認中", still: "追尾相手：停止", moving: "追尾相手：移動中",
  };
  cameraDetectionStatus.textContent = `YOLO：${labels[data.state]}`;
  const { naturalWidth: width, naturalHeight: height } = cameraView;
  cameraDetections.setAttribute("viewBox", `0 0 ${width} ${height}`);
  data.boxes.forEach(([x0, y0, x1, y1], index) => {
    const box = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    box.setAttribute("x", x0 * width);
    box.setAttribute("y", y0 * height);
    box.setAttribute("width", (x1 - x0) * width);
    box.setAttribute("height", (y1 - y0) * height);
    if (index === data.selected) box.classList.add("is-target");
    cameraDetections.append(box);
  });
}

function showCameraMessage(text) {
  renderCameraDetections(null);
  cameraView.hidden = true;
  cameraEmpty.hidden = false;
  cameraEmpty.textContent = text;
}

function startCamera(sim) {
  document.getElementById("camera-card").hidden = false;
  const missing = sim
    ? "映像なし（Gazebo を GO2_SIM_CAMERA=1 で起動）"
    : "映像なし";
  async function update() {
    if (document.hidden) {
      setTimeout(update, 1000);
      return;
    }
    try {
      const response = await fetch("/api/camera?detections=true", { signal: AbortSignal.timeout(2000) });
      if (response.status === 204) {
        showCameraMessage(missing);
      } else if (response.ok) {
        const detectionHeader = response.headers.get("X-Video-Detections");
        const data = detectionHeader ? JSON.parse(detectionHeader) : null;
        const url = URL.createObjectURL(await response.blob());
        if (cameraUrl) URL.revokeObjectURL(cameraUrl);
        cameraUrl = url;
        cameraDetections.setAttribute("hidden", "");
        cameraView.src = url;
        await cameraView.decode();
        renderCameraDetections(data);
        cameraView.hidden = false;
        cameraEmpty.hidden = true;
      } else {
        showCameraMessage(`映像エラー（${response.status}）`);
      }
    } catch {
      showCameraMessage("通信断");
    } finally {
      setTimeout(update, 200);
    }
  }
  update();
}

loadConfig().finally(updatePositions);
