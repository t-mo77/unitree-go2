const startButton = document.getElementById("follow-start");
const stopButton = document.getElementById("follow-stop");
const statusText = document.getElementById("follow-status");
let currentSocket = null;
let simulating = false;
let standing = false;
let stopping = false;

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
      resumeListening();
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

window.addEventListener("pagehide", () => currentSocket?.close());

// ---------------- 声で操作する（話すだけで聞き取る） ----------------
// マイクの音の大きさで話し始めと終わりを見つけ、その区間を WAV にして /api/voice へ送る。
// サーバーが書き起こし、止める言葉なら追尾を止めて座らせ、始める言葉なら立たせる。追尾はこのページが始める。
// 話し始めの音が欠けないよう、見つける前の PRE_ROLL_S 秒も含める。送るのは 1 つずつ、話した順。
const VAD = {
  rate: 16000,          // 送る音のサンプリング周波数 [Hz]
  preRollS: 0.35,       // 話し始めより前に含める長さ [s]
  startMs: 80,          // 大きな音がこれだけ続いたら話し始め
  endMs: 800,           // 小さな音がこれだけ続いたら話し終わり（ゆっくり・間をあけて話す人に合わせる）
  minS: 0.3,            // これより短い区間は送らない
  maxS: 5.0,            // 区間の長さの上限（指示は短いので、長い会話は切る）
  ratio: 3.0,           // まわりの音（noise）の何倍で声とみなすか
  floor: 0.01,          // 声とみなす大きさの下限（RMS）
};
const talk = document.getElementById("talk");
const talkButton = document.getElementById("talk-button");
const talkTitle = document.getElementById("talk-title");
const voice = {
  context: null, stream: null, node: null, on: false,
  noise: 0.005, loud: 0, quiet: 0, speaking: false,
  pre: [], preLength: 0, segment: [], segmentLength: 0,
  queue: [], busy: false,
};

function setTalk(state, title) {
  talk.dataset.state = state;
  talkTitle.textContent = title;
}

function idleTitle() {
  return voice.on ? "聞き取り中" : "マイク オフ";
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
    }
    await voice.context.resume();
    if (voice.context.state !== "running") {
      setTalk("idle", "クリックで開始");
      return;
    }
    voice.on = true;
    try { localStorage.setItem("follow-listen", "on"); } catch {}
    talkButton.setAttribute("aria-pressed", "true");
    setTalk("idle", idleTitle());
  } catch {
    setTalk("idle", "マイク未許可");
  }
}

function stopListening() {
  voice.on = false;
  voice.speaking = false;
  voice.segment = [];
  voice.segmentLength = 0;
  voice.context?.suspend();
  try { localStorage.setItem("follow-listen", "off"); } catch {}
  talkButton.setAttribute("aria-pressed", "false");
  if (!voice.busy) setTalk("idle", idleTitle());
}

function onAudio(samples) {
  if (!voice.on) return;
  const rate = voice.context.sampleRate;
  const ms = samples.length / rate * 1000;
  let sum = 0;
  for (const v of samples) sum += v * v;
  const rms = Math.sqrt(sum / samples.length);
  const threshold = Math.max(VAD.floor, voice.noise * VAD.ratio);
  if (rms > threshold) {
    voice.loud += ms;
    voice.quiet = 0;
  } else {
    voice.quiet += ms;
    voice.loud = 0;
    if (!voice.speaking) voice.noise += 0.05 * (rms - voice.noise);   // まわりの音の大きさに慣れる
  }

  if (voice.speaking) {
    voice.segment.push(samples);
    voice.segmentLength += samples.length;
    if (voice.quiet >= VAD.endMs || voice.segmentLength >= VAD.maxS * rate) {
      voice.speaking = false;
      const seconds = voice.segmentLength / rate;
      if (seconds >= VAD.minS + VAD.preRollS) enqueue(wavBlob(voice.segment, rate));
      voice.segment = [];
      voice.segmentLength = 0;
      if (!voice.busy) setTalk("idle", idleTitle());
    }
    return;
  }
  voice.pre.push(samples);
  voice.preLength += samples.length;
  while (voice.preLength - voice.pre[0].length >= VAD.preRollS * rate) {
    voice.preLength -= voice.pre.shift().length;
  }
  if (voice.loud >= VAD.startMs) {
    voice.speaking = true;
    voice.segment = voice.pre;
    voice.segmentLength = voice.preLength;
    voice.pre = [];
    voice.preLength = 0;
    if (!voice.busy) setTalk("recording", "聞いています");
  }
}

// 区間の音を 16 kHz・16 bit・モノラルの WAV にする（区間ごとの平均で間引く）
function wavBlob(chunks, rate) {
  const length = chunks.reduce((n, c) => n + c.length, 0);
  const all = new Float32Array(length);
  let offset = 0;
  for (const c of chunks) { all.set(c, offset); offset += c.length; }
  const step = rate / VAD.rate;
  const count = Math.floor(length / step);
  const view = new DataView(new ArrayBuffer(44 + count * 2));
  const text = (at, s) => { for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i)); };
  text(0, "RIFF"); view.setUint32(4, 36 + count * 2, true); text(8, "WAVE");
  text(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, VAD.rate, true); view.setUint32(28, VAD.rate * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  text(36, "data"); view.setUint32(40, count * 2, true);
  for (let i = 0; i < count; i++) {
    const from = Math.floor(i * step), to = Math.max(from + 1, Math.floor((i + 1) * step));
    let v = 0;
    for (let k = from; k < to; k++) v += all[k];
    v = Math.max(-1, Math.min(1, v / (to - from)));
    view.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
  }
  return new Blob([view], { type: "audio/wav" });
}

function enqueue(blob) {
  voice.queue.push(blob);
  if (!voice.busy) sendNext();
}

async function sendNext() {
  const blob = voice.queue.shift();
  if (!blob) {
    voice.busy = false;
    setTalk(voice.speaking ? "recording" : "idle", voice.speaking ? "聞いています" : idleTitle());
    return;
  }
  voice.busy = true;
  setTalk("thinking", "認識中");
  try {
    const response = await fetch("/api/voice", { method: "POST", body: blob });
    const result = await response.json();
    if (result.intent) {
      talk.querySelector("#talk-sub").textContent = `「${result.text}」`;
      statusText.textContent = result.message;
      if (response.ok && result.intent === "come" && currentSocket === null && !stopping) startFollow();
    } else if (result.text) {
      talk.querySelector("#talk-sub").textContent = `「${result.text}」（指示なし）`;
    }
  } catch {
    talk.querySelector("#talk-sub").textContent = "送信できません";
  } finally {
    updateButtons();
    sendNext();
  }
}

talkButton.addEventListener("click", () => (voice.on ? stopListening() : startListening()));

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
