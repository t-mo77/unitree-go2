const startButton = document.getElementById("follow-start");
const stopButton = document.getElementById("follow-stop");
const statusText = document.getElementById("follow-status");
let currentSocket = null;
let simulating = false;
let standing = false;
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

function updateButtons() {
  startButton.disabled = standing || stopping || currentSocket !== null;
  stopButton.disabled = stopping;
}

async function loadConfig() {
  try {
    const config = await (await fetch("/api/config")).json();
    document.getElementById("follow-mode").textContent = config.sim ? "シミュレーション" : "実機";
    simulating = config.sim;
    document.getElementById("sim-hint").hidden = !simulating;
    map.classList.toggle("sim-drag", simulating);
    if (config.camera) startCamera(config.sim);
    if (config.watch) document.getElementById("watch-link").hidden = false;
    if (config.voice) {
      document.getElementById("talk").hidden = false;
      if (voiceParts) {
        resumeListening();
        watchModel();
      } else {
        talkButton.disabled = true;   // マイクは使わない
        setTalk("idle", "声の操作を使えません");
        talkSub.textContent = "ページを読み込み直してください";
      }
    }
  } catch {
    document.getElementById("follow-mode").textContent = "接続なし";
  }
}

// 追尾開始：伏せ・おすわりなら立たせてから、追尾を始める
startButton.addEventListener("click", async () => {
  standing = true;
  updateButtons();
  statusText.textContent = "立ち上がっています…";
  try {
    const response = await fetch("/api/stand", { method: "POST" });
    const result = await response.json();
    if (stopping) return;
    statusText.textContent = result.message;
    if (response.ok) {
      standing = false;
      startFollow();
    }
  } catch {
    if (!stopping) statusText.textContent = "立ち上がりを確認できませんでした";
  } finally {
    standing = false;
    updateButtons();
  }
});

function startFollow() {
  statusText.textContent = "確認中…";
  const socket = new WebSocket(`ws://${location.host}/ws/follow`);
  currentSocket = socket;
  updateButtons();
  let finished = false;

  socket.addEventListener("open", () => {
    if (currentSocket === socket) socket.send("start");
  });
  socket.addEventListener("message", (event) => {
    if (currentSocket !== socket) return;
    const status = JSON.parse(event.data);
    statusText.textContent = status.message;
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
    }
  });
}

stopButton.addEventListener("click", async () => {
  startGate.stopped();
  const socket = currentSocket;
  currentSocket = null;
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
    const url = startGate.allows(ticket) ? "/api/voice" : "/api/voice?after_stop=1";
    const response = await fetch(url, { method: "POST", body: blob });
    const result = await response.json();
    if (result.model) answeredModel(result.model);
    if (result.intent === "stop") startGate.stopped();
    if (result.intent) {
      talkSub.textContent = `「${result.text}」`;
      statusText.textContent = result.message;
      if (response.ok && result.intent === "come" && startGate.allows(ticket) && currentSocket === null && !stopping) {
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

function drawPositions(go2, target, simTag, heading, goal) {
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
    ctx.strokeStyle = color("--muted");
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(...point(...simTag), 8, 0, 2 * Math.PI);
    ctx.stroke();
    ctx.lineWidth = 1;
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
let latestObstacles = null;
const direction = (radians) => {
  const angle = degrees(radians);
  return Math.abs(angle) <= 10 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`;
};

function drawLidar(obstacles) {
  const canvas = prepareCanvas(lidarMap);
  if (!canvas) return;
  const { ctx, color, w, h } = canvas;
  const range = Number(lidarRange.value);
  const radius = Math.max(1, Math.min(w - 56, h - 52) / 2);
  const cx = w / 2, cy = h / 2;
  const scale = radius / range;
  const ringStep = range / 2;

  ctx.strokeStyle = color("--line-strong");
  ctx.beginPath();
  ctx.moveTo(cx - radius, cy);
  ctx.lineTo(cx + radius, cy);
  ctx.moveTo(cx, cy - radius);
  ctx.lineTo(cx, cy + radius);
  ctx.stroke();
  ctx.setLineDash([3, 4]);
  for (const meters of [ringStep, range]) {
    ctx.beginPath();
    ctx.arc(cx, cy, meters * scale, 0, 2 * Math.PI);
    ctx.stroke();
  }
  ctx.setLineDash([]);

  let count = 0;
  const near = color("--stop"), far = color("--accent-text");
  for (const [forward, left] of obstacles?.points ?? []) {
    const distance = Math.hypot(forward, left);
    if (distance > range) continue;
    ctx.fillStyle = distance < 0.9 ? near : far;
    ctx.fillRect(cx - left * scale - 1.5, cy - forward * scale - 1.5, 3, 3);
    count++;
  }
  lidarCount.textContent = obstacles ? count.toLocaleString("ja-JP") : "—";

  ctx.fillStyle = color("--muted");
  ctx.textAlign = "center";
  ctx.fillText("前", cx, cy - radius - 9);
  ctx.fillText("後", cx, cy + radius + 18);
  ctx.fillText("左", cx - radius - 14, cy + 4);
  ctx.fillText("右", cx + radius + 14, cy + 4);
  ctx.fillText(`${ringStep} m`, cx + ringStep * scale / Math.SQRT2, cy - ringStep * scale / Math.SQRT2 - 6);
  ctx.fillStyle = color("--robot");
  ctx.beginPath();
  ctx.moveTo(cx, cy - 10);
  ctx.lineTo(cx - 7, cy + 7);
  ctx.lineTo(cx + 7, cy + 7);
  ctx.closePath();
  ctx.fill();
  ctx.fillText("Go2", cx, cy + 21);
  ctx.textAlign = "start";
}

function renderLidar(obstacles, disconnected) {
  latestObstacles = disconnected ? null : obstacles;
  const cloud = latestObstacles;
  const status = disconnected ? "通信断" : cloud
    ? (cloud.points.length ? "障害物点群を受信中" : "受信中・障害物点なし")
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
  const { go2 = null, uwb = null, sim_tag: simTag = null, obstacles = null, heading = null, goal = null } = data;
  renderLidar(obstacles, disconnected);
  const target = uwb?.position ?? null;
  go2Position.textContent = go2 ? `${xy(go2)} m ・ ${degrees(go2[2])}°` : "未受信";
  uwbPosition.textContent = target ? `${xy(target)} m` : "—";
  const angle = uwb?.bearing != null ? degrees(uwb.bearing) : 0;
  uwbRelative.textContent = disconnected ? "通信断"
    : uwb?.distance != null
      ? `${uwb.distance.toFixed(1)} m ${Math.abs(angle) <= 5 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`}`
    : uwb?.error ? `エラー ${uwb.error}` : "測位なし";
  drawPositions(go2, target, simTag, heading, goal);
}

// シミュレーション：地図のクリック・ドラッグでにせ UWB リモコンを動かす（送るのは 10 Hz まで）
let dragging = false, lastSent = 0, pendingPlace = null;

function placeAt(event) {
  if (!simulating || !view) return;
  const rect = map.getBoundingClientRect();
  const px = event.clientX - rect.left, py = event.clientY - rect.top;
  pendingPlace = { x: view.cx + (px - view.w / 2) / view.scale, y: view.cy - (py - view.h / 2) / view.scale };
  const now = performance.now();
  if (now - lastSent < 100) return;
  lastSent = now;
  const body = JSON.stringify(pendingPlace);
  pendingPlace = null;
  fetch("/api/sim/uwb", { method: "POST", headers: { "Content-Type": "application/json" }, body })
    .catch(() => { statusText.textContent = "リモコンの位置を送れませんでした"; });
}

map.addEventListener("pointerdown", (event) => {
  if (!simulating) return;
  dragging = true;
  map.setPointerCapture(event.pointerId);
  placeAt(event);
});
map.addEventListener("pointermove", (event) => { if (dragging) placeAt(event); });
const endDrag = (event) => {
  if (!dragging) return;
  dragging = false;
  lastSent = 0;
  placeAt(event);   // 離した位置を必ず送る
};
map.addEventListener("pointerup", endDrag);
map.addEventListener("pointercancel", endDrag);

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
let cameraUrl = null;

function showCameraMessage(text) {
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
      const response = await fetch("/api/camera", { signal: AbortSignal.timeout(2000) });
      if (response.status === 204) {
        showCameraMessage(missing);
      } else if (response.ok) {
        const url = URL.createObjectURL(await response.blob());
        cameraView.src = url;
        cameraView.hidden = false;
        cameraEmpty.hidden = true;
        if (cameraUrl) URL.revokeObjectURL(cameraUrl);
        cameraUrl = url;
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
