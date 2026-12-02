// 追尾のページ（voice_ltl/static/follow.js）を、にせの DOM の上で node の vm で動かすテスト。
// ホストの node で回す：node --test tests/js/
// 声は足すもの：follow_voice.js（window.FollowVoice）が読めなくても、追尾のボタンが動くことを確かめる。
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const STATIC = path.join(__dirname, "..", "..", "voice_ltl", "static");
const PAGE_JS = fs.readFileSync(path.join(STATIC, "follow.js"), "utf8");
const VOICE_JS = fs.readFileSync(path.join(STATIC, "follow_voice.js"), "utf8");
const RATE = 48000;

class Listeners {
  constructor() {
    this.listeners = {};
  }

  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }

  removeEventListener(type, fn) {
    this.listeners[type] = (this.listeners[type] ?? []).filter((f) => f !== fn);
  }

  dispatch(type, event = {}) {
    for (const fn of [...(this.listeners[type] ?? [])]) fn(event);
  }
}

class FakeElement extends Listeners {
  constructor(id) {
    super();
    this.id = id;
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
    this.dataset = {};
    this.style = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
    this.clientWidth = 0;   // 地図は描かない
    this.clientHeight = 0;
  }

  click() {
    this.dispatch("click");
  }

  setPointerCapture() {}
  getBoundingClientRect() { return { left: 0, top: 0 }; }
  getContext() { return null; }
}

class FakeSocket extends Listeners {
  static OPEN = 1;

  constructor(url) {
    super();
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.closed = false;
    FakeSocket.made.push(this);
  }

  send(message) {
    this.sent.push(message);
  }

  close() {
    this.closed = true;
  }
}

// マイクの音の処理（AudioContext・AudioWorkletNode）。worklet の port.onmessage に音を渡せる
class FakeAudioContext extends Listeners {
  constructor() {
    super();
    this.state = "running";
    this.sampleRate = RATE;
    this.audioWorklet = { addModule: async () => {} };
  }

  createMediaStreamSource() { return { connect() {} }; }
  resume() { return Promise.resolve(); }
  close() { return Promise.resolve(); }
}

function reply(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data, blob: async () => null };
}

const settle = async (times = 5) => {
  for (let i = 0; i < times; i++) await new Promise((resolve) => setImmediate(resolve));
};

/** follow.js を読み込んだページ。voiceParts が true なら、先に follow_voice.js を同じページで読む
    （ブラウザと同じく window.FollowVoice になる）。false なら読めなかったとき。関数なら、読んだ
    FollowVoice をその関数で変えたもの（古い follow_voice.js をキャッシュから読んだときなど）。microphone が "allow"
    なら、マイクを許可して聞き始める（"wait" なら許可を待ったまま）。answers は URL ごとの答え（関数
    なら呼んだ値、Error なら投げる）。タイマーは覚えるだけで、fire(ms) でその長さのものを動かす。 */
function loadPage({ voice = true, voiceParts = false, microphone = "wait", answers = {} } = {}) {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, new FakeElement(id));
    return elements.get(id);
  };
  const requests = [];
  const timers = [];
  const asked = [];
  const worklets = [];
  const clock = { now: 0 };
  FakeSocket.made = [];
  const track = Object.assign(new Listeners(), { stop() {} });
  const stream = { getAudioTracks: () => [track], getTracks: () => [track] };
  const page = new Listeners();
  Object.assign(page, {
    document: { getElementById: element, hidden: false },
    location: { host: "localhost:8810" },
    navigator: {
      mediaDevices: {
        getUserMedia: (constraints) => {
          asked.push(constraints);
          return microphone === "allow" ? Promise.resolve(stream) : new Promise(() => {});
        },
      },
    },
    AudioContext: FakeAudioContext,
    AudioWorkletNode: class {
      constructor() {
        this.port = { onmessage: null };
        worklets.push(this);
      }
    },
    WebSocket: FakeSocket,
    AbortSignal: { timeout: () => undefined },
    performance: { now: () => clock.now },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    URL,
    console,
    setTimeout: (fn, ms) => timers.push({ fn, ms, cleared: false }),
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    fetch: async (url, options = {}) => {
      requests.push({ url, method: options.method ?? "GET", body: options.body });
      if (url === "/api/config") return reply({ control: "own", sim: false, camera: false, voice });
      const answer = answers[url];
      if (answer instanceof Error) throw answer;
      return typeof answer === "function" ? answer(options) : answer ?? reply({});
    },
  });
  page.window = page;
  page.self = page;
  vm.createContext(page);
  if (voiceParts) vm.runInContext(VOICE_JS, page, { filename: "follow_voice.js" });
  if (typeof voiceParts === "function") page.FollowVoice = voiceParts(page.FollowVoice);
  vm.runInContext(PAGE_JS, page, { filename: "follow.js" });
  const fire = (ms) => {
    for (const t of timers) {
      if (t.ms === ms && !t.cleared) {
        t.cleared = true;
        t.fn();
      }
    }
  };
  return { page, element, requests, timers, fire, clock, microphone: asked, worklets, sockets: FakeSocket.made };
}

/** マイクに言葉を言う：0.6 s の声（220 Hz）と 0.8 s の静かさを、20 ms ずつ worklet から送る。
    言い終わりの 0.5 s あとに、ページが区切りを PC に送る。clock は音の分だけ進める。 */
function speak({ worklets, clock }) {
  const samples = Float32Array.from({ length: Math.round(1.4 * RATE) },
    (_, i) => (i < 0.6 * RATE ? 0.2 * Math.sin(2 * Math.PI * 220 * i / RATE) : 0));
  const frame = RATE * 0.02;
  for (let i = 0; i < samples.length; i += frame) {
    clock.now += 20;
    worklets.at(-1).port.onmessage({ data: samples.subarray(i, i + frame) });
  }
}

test("the follow buttons work without follow_voice.js", async () => {
  const { element, requests, sockets, microphone } = loadPage({ voiceParts: false });
  await settle();
  const start = element("follow-start");
  assert.equal(start.disabled, false);

  start.click();                               // 開始ボタン
  assert.equal(sockets.length, 1);
  assert.equal(sockets[0].url, "ws://localhost:8810/ws/follow");
  assert.equal(start.disabled, true);
  assert.equal(element("follow-status").textContent, "Go2 の姿勢とセンサーを確認しています…");

  element("follow-stop").click();              // 停止ボタン
  await settle();
  assert.equal(sockets[0].closed, true);
  assert.ok(requests.some((r) => r.url === "/api/stop" && r.method === "POST"));
  assert.equal(start.disabled, false);

  element("follow-stand").click();             // 立たせるボタン
  await settle();
  assert.ok(requests.some((r) => r.url === "/api/stand" && r.method === "POST"));

  // 声の操作は使えないと出し、マイクは使わない
  const status = element("voice-status");
  assert.equal(status.dataset.state, "error");
  assert.match(status.textContent, /^声の操作を使えません/);
  assert.equal(element("voice-area").hidden, false);
  assert.deepEqual(microphone, []);
  assert.ok(!requests.some((r) => r.url.startsWith("/api/voice")));
});

test("the page hides the voice area when voice is off, even without follow_voice.js", async () => {
  const { element, microphone } = loadPage({ voice: false, voiceParts: false });
  await settle();
  assert.equal(element("voice-area").hidden, true);
  assert.deepEqual(microphone, []);
});

test("a follow_voice.js without some parts (an old cached one) leaves voice off and the buttons work", async () => {
  // follow.js が使う部品のどれかが関数でなければ、follow_voice.js が無いときと同じにする
  const used = ["StartGate", "VoiceStatus", "VoiceSegmenter", "VoiceQueue", "sendVoice"];
  const partials = [
    ...used.map((name) => [`without ${name}`, (api) => ({ ...api, [name]: undefined })]),
    ["StartGate is not a function", (api) => ({ ...api, StartGate: {} })],
    ["an empty FollowVoice", () => ({})],
    ["FollowVoice is not an object", () => 42],
  ];
  for (const [label, voiceParts] of partials) {
    const { element, requests, sockets, microphone } = loadPage({ voiceParts });
    await settle();
    assert.equal(element("follow-mode").textContent, "UWB 追尾・障害物判定は Go2 本体", label);   // 設定を読んだ
    assert.ok(requests.some((r) => r.url === "/api/position"), label);                       // 位置を見始めた
    const status = element("voice-status");
    assert.equal(status.dataset.state, "error", label);
    assert.match(status.textContent, /^声の操作を使えません/, label);
    assert.deepEqual(microphone, [], label);                                                 // マイクは使わない
    assert.ok(!requests.some((r) => r.url.startsWith("/api/voice")), label);

    const start = element("follow-start");
    start.click();                             // 開始ボタン
    assert.equal(sockets.length, 1, label);
    element("follow-stop").click();            // 停止ボタン
    await settle();
    assert.equal(sockets[0].closed, true, label);
    assert.ok(requests.some((r) => r.url === "/api/stop" && r.method === "POST"), label);
    assert.equal(start.disabled, false, label);
  }
});

test("with follow_voice.js the page asks for the microphone and the buttons work", async () => {
  const { element, microphone, sockets } = loadPage({ voiceParts: true });
  await settle();
  assert.equal(microphone.length, 1);
  assert.equal(element("voice-status").textContent, "マイクの許可を待っています…");
  element("follow-start").click();
  assert.equal(sockets.length, 1);
});

// ---------------- 声の答えから、ページのボタンと同じことをする（follow.js のつなぎ） ----------------
const COME = { text: "来て", command: "come", message: "「来て」を聞き取りました" };
const STOP = { text: "止まって", command: "stop", message: "「止まって」で止めました" };

const READY = { "/api/voice/state": () => reply({ state: "ready" }) };

function listeningPage(voiceAnswers) {
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { ...READY, "/api/voice": () => reply(voiceAnswers.shift()) },
  });
  return page;
}

test("a heard come starts following like the start button, and a heard stop stops like the stop button", async () => {
  const answers = [COME, STOP];
  const page = listeningPage(answers);
  const { element, requests, sockets } = page;
  await settle();
  assert.equal(element("voice-status").textContent, "聞いています");
  assert.equal(element("voice-status").dataset.state, "listening");

  speak(page);                                 // 「来て」
  await settle();
  const sent = requests.filter((r) => r.url === "/api/voice");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].method, "POST");
  assert.equal(new DataView(sent[0].body).getUint32(24, true), 16000);   // 16 kHz の WAV
  assert.equal(sockets.length, 1);             // 開始ボタンと同じ
  assert.equal(sockets[0].url, "ws://localhost:8810/ws/follow");
  assert.equal(element("follow-start").disabled, true);
  assert.equal(element("voice-heard").textContent, "聞き取った言葉：「来て」 → 追尾の開始を指示しました");

  speak(page);                                 // 「止まって」
  await settle();
  assert.equal(sockets[0].closed, true);       // 停止ボタンと同じ
  assert.ok(requests.some((r) => r.url === "/api/stop" && r.method === "POST"));
  assert.equal(element("voice-heard").textContent, "聞き取った言葉：「止まって」 → 「止まって」で止めました");
});

test("a heard come while following does not start, shows busy for 5 s and then listening again", async () => {
  const answers = [COME];
  const page = listeningPage(answers);
  const { element, sockets, fire } = page;
  await settle();
  element("follow-start").click();             // 開始ボタンで追尾中
  assert.equal(sockets.length, 1);

  speak(page);                                 // 追尾中に「来て」
  await settle();
  assert.equal(sockets.length, 1);             // 2 つ目は始めない
  assert.equal(element("voice-heard").textContent, "聞き取った言葉：「来て」 → 追尾は始めませんでした");
  assert.equal(element("voice-status").dataset.state, "busy");
  assert.match(element("voice-status").textContent, /^いまは始められません/);
  fire(5000);
  assert.equal(element("voice-status").textContent, "聞いています");
  assert.equal(element("voice-status").dataset.state, "listening");
});

test("an error answer only shows text and leaves the buttons alone", async () => {
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { ...READY, "/api/voice": () => reply({ message: "音声が長すぎます" }, 413) },
  });
  const { element, requests, sockets } = page;
  await settle();
  speak(page);
  await settle();
  assert.equal(element("voice-heard").textContent, "声を確かめられませんでした（音声が長すぎます）");
  assert.equal(sockets.length, 0);
  assert.ok(!requests.some((r) => r.url === "/api/stop"));
  assert.equal(element("follow-start").disabled, false);
});

// ---------------- PC の音声認識のモデルが使えるか（GET /api/voice/state） ----------------
test("the voice status waits for the model, polling every 2 s until it is ready and every 10 s after", async () => {
  const states = ["loading", "loading", "ready"];
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { "/api/voice/state": () => reply({ state: states.shift() }) },
  });
  const { element, requests, timers, fire } = page;
  const polls = () => requests.filter((r) => r.url === "/api/voice/state").length;
  const waiting = () => timers.filter((t) => t.ms === 2000 && !t.cleared).length;
  await settle();
  const status = element("voice-status");
  assert.match(status.textContent, /モデルを読み込んでいます…/);   // マイクは聞いているが、まだ緑にしない
  assert.equal(status.dataset.state, "waiting");
  assert.equal(polls(), 1);
  assert.equal(waiting(), 1);
  fire(2000);
  await settle();
  assert.equal(polls(), 2);
  assert.match(status.textContent, /モデルを読み込んでいます…/);
  fire(2000);
  await settle();
  assert.equal(polls(), 3);
  assert.equal(status.textContent, "聞いています");
  assert.equal(status.dataset.state, "listening");
  assert.equal(waiting(), 0);                  // 使えるようになったら、2 秒ごとには見ない
  assert.equal(timers.filter((t) => t.ms === 10000 && !t.cleared).length, 1);   // 10 秒ごとに見る
});

test("after ready the page keeps looking, and goes back to loading when the PC loads the model again", async () => {
  // 追尾のページ（PC）を起動し直すと、新しい PC はモデルを読み直す。ページは開いたままなので、
  // 緑の「聞いています」のままにしない
  const states = ["ready", "loading", "failed", "ready"];
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { "/api/voice/state": () => reply({ state: states.shift() }) },
  });
  const { element, timers, fire } = page;
  const next = () => timers.filter((t) => !t.cleared && (t.ms === 2000 || t.ms === 10000)).map((t) => t.ms);
  await settle();
  const status = element("voice-status");
  assert.equal(status.textContent, "聞いています");
  assert.deepEqual(next(), [10000]);
  fire(10000);
  await settle();
  assert.match(status.textContent, /モデルを読み込んでいます…/);
  assert.equal(status.dataset.state, "waiting");
  assert.deepEqual(next(), [2000]);            // 使えるまでは 2 秒ごと
  fire(2000);
  await settle();
  assert.match(status.textContent, /^音声認識のモデルを読み込めません/);
  assert.equal(status.dataset.state, "error");
  fire(2000);
  await settle();
  assert.equal(status.textContent, "聞いています");
  assert.deepEqual(next(), [10000]);
});

// PC の /api/voice の答えの error（voice_ltl/voice_command.py の MODEL_LOADING・HEAR_FAILED）
const MODEL_LOADING = "音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）";
const HEAR_FAILED = "聞き取れませんでした（音声認識を準備できません）";

test("a voice answer that says the model is loading or failed turns the status back at once", async () => {
  const answers = [
    { text: "", command: null, error: MODEL_LOADING, message: MODEL_LOADING },
    { text: "", command: null, error: HEAR_FAILED, message: HEAR_FAILED },
  ];
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { ...READY, "/api/voice": () => reply(answers.shift()) },
  });
  const { element, timers, fire, sockets, requests } = page;
  const next = () => timers.filter((t) => !t.cleared && (t.ms === 2000 || t.ms === 10000)).map((t) => t.ms);
  await settle();
  const status = element("voice-status");
  assert.equal(status.textContent, "聞いています");
  assert.deepEqual(next(), [10000]);

  speak(page);                                 // PC はモデルを読み込み中（起動し直した）
  await settle();
  assert.match(status.textContent, /モデルを読み込んでいます…/);
  assert.equal(status.dataset.state, "waiting");
  assert.deepEqual(next(), [2000]);            // 10 秒を待たずに、2 秒後に見る
  fire(2000);
  await settle();
  assert.equal(status.textContent, "聞いています");

  speak(page);                                 // PC はモデルを読めなかった
  await settle();
  assert.match(status.textContent, /^音声認識のモデルを読み込めません/);
  assert.equal(status.dataset.state, "error");
  assert.deepEqual(next(), [2000]);
  fire(2000);
  await settle();
  assert.equal(status.textContent, "聞いています");

  assert.equal(sockets.length, 0);             // 始めも止めもしない
  assert.ok(!requests.some((r) => r.url === "/api/stop"));
});

test("the voice status says when the model cannot be used, and keeps looking", async () => {
  const states = ["failed", "loading", "ready"];
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { "/api/voice/state": () => reply({ state: states.shift() }) },
  });
  const { element, fire } = page;
  await settle();
  const status = element("voice-status");
  assert.match(status.textContent, /^音声認識のモデルを読み込めません/);
  assert.equal(status.dataset.state, "error");
  fire(2000);
  await settle();
  assert.match(status.textContent, /モデルを読み込んでいます…/);
  fire(2000);
  await settle();
  assert.equal(status.textContent, "聞いています");
});

test("a failed look at the model does not stop the page, and it looks again", async () => {
  let calls = 0;
  const page = loadPage({
    voiceParts: true,
    microphone: "allow",
    answers: { "/api/voice/state": () => (++calls === 1 ? Promise.reject(new TypeError("offline")) : reply({ state: "ready" })) },
  });
  const { element, fire, sockets } = page;
  await settle();
  assert.match(element("voice-status").textContent, /モデルを読み込んでいます…/);
  element("follow-start").click();             // ボタンはそのまま使える
  assert.equal(sockets.length, 1);
  fire(2000);
  await settle();
  assert.equal(element("voice-status").textContent, "聞いています");
});

test("the model is not polled when voice is off or its parts are missing", async () => {
  for (const options of [{ voice: false, voiceParts: true }, { voice: true, voiceParts: false }]) {
    const { requests } = loadPage(options);
    await settle();
    assert.ok(!requests.some((r) => r.url === "/api/voice/state"), JSON.stringify(options));
  }
});
