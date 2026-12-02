const startButton = document.getElementById("follow-start");
const stopButton = document.getElementById("follow-stop");
const statusText = document.getElementById("follow-status");
const standButton = document.getElementById("follow-stand");
let currentSocket = null;
let simulating = false;
let standing = false;
let stopping = false;
// 声の操作の部品（follow_voice.js の FollowVoice）。声は足すもの：読めなかったときや、使う部品の
// どれかが関数でないとき（古い follow_voice.js をキャッシュから読んだなど）は声の操作だけを止め、
// 追尾のボタンはそのまま使う（ここで例外を出すと、ボタンが 1 つも動かず、設定も位置も読まない）。
const VOICE_PARTS_USED = ["StartGate", "VoiceStatus", "VoiceSegmenter", "VoiceQueue", "sendVoice"];
const voiceParts = VOICE_PARTS_USED.every((name) => typeof window.FollowVoice?.[name] === "function")
  ? window.FollowVoice : null;
// 開始ボタンが押せるかと、最後に押せなかった時刻か止めた時刻（follow_voice.js の StartGate）。
// 「来て」は、言い始めてから答えが来るまでずっと開始ボタンが押せて、止めてもいないときだけ始める。
// 部品が無いときは、何も覚えない門（声の操作は動かさない）。
const startGate = voiceParts ? new voiceParts.StartGate() : { update() {}, stopped() {} };

function updateButtons() {
  startButton.disabled = standing || stopping || currentSocket !== null;
  standButton.disabled = startButton.disabled;
  stopButton.disabled = stopping;
  startGate.update(!startButton.disabled);
}

async function loadConfig() {
  try {
    const config = await (await fetch("/api/config")).json();
    document.getElementById("follow-mode").textContent =
      config.sim ? "UWB 追尾・シミュレーション" : "UWB 追尾・障害物判定は Go2 本体";
    simulating = config.sim;
    document.getElementById("obstacle-label").textContent = simulating ? "障害物（点群）" : "LiDAR 点群（参考）";
    document.getElementById("sim-hint").hidden = !simulating;
    map.classList.toggle("sim-drag", simulating);
    if (config.camera) startCamera(config.sim);
    if (!config.voice) voiceArea.hidden = true;
    else if (!voiceParts) showVoiceStatus(VOICE_NO_PARTS, "error");   // マイクは使わない
    else {
      startListening();   // 待たない（マイクの許可を待つ間も位置を出す）
      watchVoiceModel();
    }
  } catch {
    document.getElementById("follow-mode").textContent = "追尾のやり方: 読み取れません";
    showMicStatus("声の操作の設定を読み取れません", "error");
  }
}

standButton.addEventListener("click", async () => {
  standing = true;
  updateButtons();
  statusText.textContent = "Go2 を立たせています…";
  try {
    const result = await (await fetch("/api/stand", { method: "POST" })).json();
    if (!stopping) statusText.textContent = result.message;
  } catch {
    if (!stopping) statusText.textContent = "立ち上がりを確認できませんでした";
  } finally {
    standing = false;
    updateButtons();
  }
});

// 開始ボタンと「来て」（声の操作）の中身
function startFollowing() {
  statusText.textContent = "Go2 の姿勢とセンサーを確認しています…";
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

// 停止ボタンと「止まって」（声の操作）の中身
async function stopFollowing() {
  startGate.stopped();
  const socket = currentSocket;
  currentSocket = null;
  stopping = true;
  updateButtons();
  socket?.close();
  statusText.textContent = "歩行・旋回の停止を確認しています…";
  try {
    const response = await fetch("/api/stop", { method: "POST" });
    const result = await response.json();
    statusText.textContent = result.message;
  } catch {
    statusText.textContent = "Go2 の停止を確認できません。純正リモコンで非常停止してください。";
  } finally {
    stopping = false;
    updateButtons();
  }
}

startButton.addEventListener("click", () => startFollowing());
stopButton.addEventListener("click", () => stopFollowing());

window.addEventListener("pagehide", () => {
  startGate.stopped();
  currentSocket?.close();
});

// 声の操作（「来て」「止まって」）：ページを開いたらすぐマイクを聞く（スイッチは無い）。声の区切りの
// 切り出しと WAV は follow_voice.js（FollowVoice）、文字にして言葉を決めるのは PC（POST /api/voice）。
// 「止まって」は PC がその場で止め、ページも停止ボタンと同じことをする。「来て」は開始ボタンが
// 押せるときだけ、開始ボタンと同じことをする（言い始めてから答えが来るまでに止めたか、開始ボタンが
// 押せない間があったら始めない）。声の失敗はこの欄に出すだけで、追尾のボタンはそのまま使える。
// 答えからすることを決めるのも follow_voice.js（sendVoice）で、ここはボタンと欄をつなぐだけ。
const voiceArea = document.getElementById("voice-area");
const voiceStatus = document.getElementById("voice-status");
const voiceHeard = document.getElementById("voice-heard");
const VOICE_LISTENING = "聞いています";
const VOICE_PRESS = "画面のどこかを押すと声の操作が始まります";
const VOICE_NO_PARTS = "声の操作を使えません（声の部品を読み込めませんでした。ページを読み込み直してください）";
let voiceResumeArmed = false;

function showVoiceStatus(text, state) {
  voiceStatus.textContent = text;
  voiceStatus.dataset.state = state;
}

// 声の欄（follow_voice.js の VoiceStatus：マイクの様子と PC のモデルが使えるかを合わせて出し、
// 「いまは始められません」をしばらく重ねる）
const voiceBoard = voiceParts ? new voiceParts.VoiceStatus(showVoiceStatus) : null;

// マイクと音の処理の様子を声の欄に出す
function showMicStatus(text, state) {
  if (voiceBoard) voiceBoard.mic(text, state);
  else showVoiceStatus(text, state);
}

function microphoneProblem(error) {
  switch (error?.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "マイクの使用が許可されていません（アドレスバーの印からマイクを許可し、ページを読み込み直してください）";
    case "NotFoundError":
    case "OverconstrainedError":
      return "マイクが見つかりません";
    case "NotReadableError":
    case "AbortError":
      return "マイクを読み取れません（ほかのアプリが使っているかもしれません）";
    default:
      return `マイクを開けません（${error?.name || error}）`;
  }
}

// Chrome はページを 1 回押すまで音の処理を止めることがある（自動再生の決まり）。最初に押されたとき
// （捕まえる側で受ける）に再開する。タッチの画面では指を離したときが「押した」になるので pointerup も見る。
function resumeOnFirstPress(context) {
  if (voiceResumeArmed) return;
  voiceResumeArmed = true;
  const events = ["pointerdown", "pointerup", "keydown"];
  const resume = () => context.resume().catch(() => {});
  const resumed = () => {
    if (context.state !== "running") return;
    for (const name of events) window.removeEventListener(name, resume, true);
    context.removeEventListener("statechange", resumed);
    voiceResumeArmed = false;
  };
  for (const name of events) window.addEventListener(name, resume, true);
  context.addEventListener("statechange", resumed);
}

async function startListening() {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    showMicStatus("マイクが使えません：このブラウザでは録音できません（http://localhost で開いてください）", "error");
    return;
  }
  showMicStatus("マイクの許可を待っています…", "waiting");
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (error) {
    showMicStatus(`マイクが使えません：${microphoneProblem(error)}`, "error");
    return;
  }
  let context = null;
  try {
    context = new AudioContext();
    await context.audioWorklet.addModule("/static/follow_voice_worklet.js");
    const capture = new AudioWorkletNode(context, "follow-voice-capture",
                                         { numberOfInputs: 1, numberOfOutputs: 0 });
    const rate = context.sampleRate;
    const segmenter = new voiceParts.VoiceSegmenter({
      sampleRate: rate,
      onSegment: (samples) => {
        const endedAt = performance.now();
        queueVoice({ samples, rate, endedAt, startedAt: endedAt - samples.length / rate * 1000 });
      },
    });
    capture.port.onmessage = (event) => segmenter.push(event.data);
    context.createMediaStreamSource(stream).connect(capture);
    const showState = () => {
      if (context.state === "running") {
        showMicStatus(VOICE_LISTENING, "listening");
      } else if (context.state === "suspended") {
        showMicStatus(VOICE_PRESS, "waiting");
        resumeOnFirstPress(context);
      } else {
        showMicStatus("マイクが使えません：音の処理が止まりました", "error");
      }
    };
    context.addEventListener("statechange", showState);
    showState();
    stream.getAudioTracks()[0]?.addEventListener("ended", () => {
      showMicStatus("マイクが使えません：マイクが外されました", "error");
    });
  } catch (error) {
    for (const track of stream.getTracks()) track.stop();
    context?.close().catch(() => {});
    showMicStatus(`マイクが使えません：音の処理を始められません（${error?.message || error}）`, "error");
  }
}

// PC の音声認識のモデルが使えるか（GET /api/voice/state）を見て、声の欄に出す（読み込み中・使えない）。
// 使えるまでは 2 秒ごと、使えるようになってからも 10 秒ごとに見る（追尾のページを起動し直すと、
// 新しい PC はモデルを読み直す。開いたままのページを緑の「聞いています」のままにしない）。
// 声の答えでモデルがまだ・もう使えないと分かったときも（showVoiceModel）、すぐ声の欄を戻す。
const VOICE_MODEL_EVERY_MS = 2000;
const VOICE_MODEL_READY_EVERY_MS = 10000;
let voiceModelTimer = null;   // 次に見るタイマー（見ている間は null）

async function watchVoiceModel() {
  voiceModelTimer = null;
  let ready = false;
  try {
    const response = await fetch("/api/voice/state", { signal: AbortSignal.timeout(1500) });
    if (response.ok) {
      const { state } = await response.json();
      voiceBoard.model(state);
      ready = state === "ready";
    }
  } catch {
    // 届かなければ、次にもう一度見る
  }
  voiceModelTimer = setTimeout(watchVoiceModel, ready ? VOICE_MODEL_READY_EVERY_MS : VOICE_MODEL_EVERY_MS);
}

// 声の答えから、モデルがまだ・もう使えないと分かった（"loading"・"failed"）。すぐ声の欄を戻し、
// 次は 10 秒を待たずに 2 秒後に見る（見ている最中なら、見終わったときに決める）
function showVoiceModel(state) {
  voiceBoard.model(state);
  if (voiceModelTimer === null) return;
  clearTimeout(voiceModelTimer);
  voiceModelTimer = setTimeout(watchVoiceModel, VOICE_MODEL_EVERY_MS);
}

// 送るのは 1 つずつ。送っている間に来た区切りは、順に待たせて送る（新しい 3 つまで。それより来たら、
// 待っている中のいちばん古いものを捨てる。いまの言葉を優先する）
let voiceQueue = null;

// sendVoice（follow_voice.js）に渡す、このページのボタンと欄
const voicePage = {
  gate: startGate,
  post: (body) => fetch("/api/voice", { method: "POST", headers: { "Content-Type": "audio/wav" }, body }),
  startFollowing,
  stopFollowing,
  showHeard: (text) => { voiceHeard.textContent = text; },
  showBusy: () => voiceBoard?.busy(),
  showModel: showVoiceModel,
};

function queueVoice(segment) {
  voiceQueue ??= new voiceParts.VoiceQueue((s) => voiceParts.sendVoice(voicePage, s), 3);
  voiceQueue.push(segment);
}

const map = document.getElementById("follow-map");
const go2Position = document.getElementById("go2-position");
const uwbPosition = document.getElementById("uwb-position");
const uwbRelative = document.getElementById("uwb-relative");
const uwbChannel = document.getElementById("uwb-channel");
const degrees = (radians) => Math.round(radians * 180 / Math.PI);
const xy = ([x, y]) => `x ${x.toFixed(2)} m, y ${y.toFixed(2)} m`;

// 最後に描いた地図の座標変換（シミュレーションでクリック位置をオドメトリ座標に直す）
let view = null;

function drawPositions(go2, target, simTag = null, obstacles = null, heading = null) {
  const w = map.clientWidth, h = map.clientHeight;
  if (!w || !h) return;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.round(w * ratio), height = Math.round(h * ratio);
  if (map.width !== width || map.height !== height) {
    map.width = width;
    map.height = height;
  }
  const ctx = map.getContext("2d");
  const css = getComputedStyle(map);
  const color = (name) => css.getPropertyValue(name).trim();
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.font = `12px ${color("--font")}`;
  if (!go2) {
    ctx.fillStyle = color("--muted");
    ctx.fillText("Go2 の位置が届いていません", 16, 26);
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

  // 点群の障害物：Go2 に近いほど目立つ色
  if (obstacles?.points?.length) {
    const near = color("--stop"), mid = color("--warn"), far = color("--edge");
    const size = Math.max(3, Math.min(8, 0.1 * scale));
    for (const [x, y] of obstacles.points) {
      const [px, py] = point(x, y);
      if (px < -size || py < -size || px > w + size || py > h + size) continue;
      const d = Math.hypot(x - gx, y - gy);
      ctx.fillStyle = d < 0.9 ? near : d < 1.5 ? mid : far;
      ctx.fillRect(px - size / 2, py - size / 2, size, size);
    }
  }

  // 追尾中に進もうとしている向き（障害物をよけるときはリモコンの方向からそれる）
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

const obstacleRow = document.getElementById("obstacle-row");
const obstacleInfo = document.getElementById("obstacle-info");
const direction = (radians) => {
  const angle = degrees(radians);
  return Math.abs(angle) <= 10 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`;
};

function renderObstacles(data, disconnected) {
  const shown = !disconnected && "obstacles" in data;
  obstacleRow.hidden = !shown;
  document.getElementById("cloud-hint").hidden = !shown;
  if (!shown) return;
  const o = data.obstacles;
  obstacleInfo.style.color = "";
  if (!o) {
    obstacleInfo.textContent = "点群が届いていません";
    obstacleInfo.style.color = "var(--warn)";
    return;
  }
  const free = o.front_free;
  const front = free == null ? "前方に障害物なし"
    : free < 0.3 ? `前方 ${free.toFixed(2)} m に障害物あり`
    : `前方 ${free.toFixed(2)} m 先に障害物`;
  const nearest = o.nearest == null ? "周りに障害物なし"
    : `いちばん近い障害物 ${o.nearest.toFixed(2)} m（${direction(o.nearest_bearing)}）`;
  obstacleInfo.textContent = `${front}・${nearest}`;
  if (free != null && free < 0.3) obstacleInfo.style.color = "var(--stop-text)";
  else if (free != null && free < 1.0) obstacleInfo.style.color = "var(--warn)";
}

function renderPositions(data, disconnected = false) {
  const { go2 = null, uwb = null, sim_tag: simTag = null, obstacles = null, heading = null } = data;
  renderObstacles(data, disconnected);
  const target = uwb?.position ?? null;
  go2Position.textContent = go2 ? `${xy(go2)}、向き ${degrees(go2[2])}°` : "未受信";
  uwbPosition.textContent = disconnected ? "サーバーとの通信が途切れました"
    : target ? xy(target)
    : uwb?.error ? `UWB エラー（${uwb.error}）`
    : uwb?.distance != null ? "Go2 の位置待ち" : "測位データなし";
  const angle = uwb?.bearing != null ? degrees(uwb.bearing) : 0;
  uwbRelative.textContent = uwb?.distance != null
    ? `${uwb.distance.toFixed(2)} m、${angle === 0 ? "正面" : `${angle > 0 ? "左" : "右"} ${Math.abs(angle)}°`}`
    : "—";
  uwbChannel.textContent = uwb?.channel ?? "—";
  drawPositions(go2, target, simTag, obstacles, heading);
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
    ? "映像がありません。Gazebo を GO2_SIM_CAMERA=1 で起動するとカメラが付きます（偽の Go2 には映像がありません）。"
    : "映像がありません。Go2 の動画サービスから画像が届いていません。";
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
        showCameraMessage(`映像を読み込めません（${response.status}）`);
      }
    } catch {
      showCameraMessage("サーバーとの通信が途切れました");
    } finally {
      setTimeout(update, 200);
    }
  }
  update();
}

loadConfig().finally(updatePositions);
