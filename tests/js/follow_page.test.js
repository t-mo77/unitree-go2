// 追尾のページ（voice_ltl/static/follow.js）を、にせの DOM の上で node の vm で動かすテスト。
// ホストの node で回す：node --test tests/js/
// 声は足すもの：follow_voice.js（window.FollowVoice）が読めなくても、追尾のボタンが動くことを確かめる。
// 声の答えとボタンのつなぎ（「来て」で追尾を始める・止めたあとの「来て」では始めない）と、
// 音声認識のモデルの様子をマイクの欄に出し続けることも確かめる。
// 「見守り」は、このページを離れずに /watch を上に重ねる（離れると追尾が止まる）ことも確かめる。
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
    this.hidden = id === "talk";   // follow.html で隠してあるもの
    this.disabled = false;
    this.dataset = {};
    this.attributes = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
    this.clientWidth = 0;   // 地図は描かない
    this.clientHeight = 0;
  }

  click() {
    this.dispatch("click");
  }

  // 見守りを重ねる <dialog>・<iframe>
  showModal() { this.open = true; }
  replaceChildren(...children) { this.children = children; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.dispatch("close");
  }
  focus() {}

  // 追尾・LiDAR の設定の欄（<details> の中の form）。開いたときだけ中身を作るので、ここでは空
  closest(selector) {
    this.parents ??= new Map();
    if (!this.parents.has(selector)) this.parents.set(selector, new FakeElement(`${this.id} ${selector}`));
    return this.parents.get(selector);
  }

  querySelectorAll() { return []; }
  before() {}
  append() {}
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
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
    this.state = "suspended";
    this.sampleRate = RATE;
    this.audioWorklet = { addModule: async () => {} };
  }

  createMediaStreamSource() { return { connect() {} }; }
  resume() { this.state = "running"; return Promise.resolve(); }
  suspend() { this.state = "suspended"; return Promise.resolve(); }
}

function reply(data, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => data, blob: async () => null };
}

const settle = async (times = 8) => {
  for (let i = 0; i < times; i++) await new Promise((resolve) => setImmediate(resolve));
};

/** follow.js を読み込んだページ。voiceParts が true なら、先に follow_voice.js を同じページで読む
    （ブラウザと同じく window.FollowVoice になる）。false なら読めなかったとき。関数なら、読んだ
    FollowVoice をその関数で変えたもの（古い follow_voice.js をキャッシュから読んだときなど）。
    answers は URL ごとの答え（関数なら呼んだ値、Error なら投げる）。タイマーは覚えるだけで、
    fire(ms) でその長さのものを動かす。 */
function loadPage({ voice = true, voiceParts = true, answers = {}, watch = false } = {}) {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, new FakeElement(id));
    return elements.get(id);
  };
  const requests = [];
  const timers = [];
  const asked = [];
  const worklets = [];
  FakeSocket.made = [];
  const stream = { getAudioTracks: () => [], getTracks: () => [] };
  const stored = new Map();
  const page = new Listeners();
  Object.assign(page, {
    // createElement：シミュレーションの人の速さの欄に ▲▼ を足す（中身は見ない）
    document: { getElementById: element, createElement: (tag) => new FakeElement(tag), hidden: false },
    location: { host: "localhost:8810", origin: "http://localhost:8810", pathname: "/", search: "", hash: "" },
    // 履歴：戻る・進むは、ブラウザと同じく少しあとに popstate
    history: {
      state: null,
      entries: [""],
      at: 0,
      pushState(state, title, url) {
        this.entries.splice(this.at + 1, Infinity, url);
        this.at += 1;
        page.location.hash = url;
      },
      replaceState(state, title, url) {
        this.entries[this.at] = url.startsWith("#") ? url : "";
        page.location.hash = this.entries[this.at];
      },
      back() {
        if (this.at === 0) return;
        this.at -= 1;
        setImmediate(() => { page.location.hash = this.entries[this.at]; page.dispatch("popstate"); });
      },
    },
    navigator: {
      mediaDevices: {
        getUserMedia: (constraints) => {
          asked.push(constraints);
          return Promise.resolve(stream);
        },
      },
    },
    localStorage: { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v) },
    AudioContext: FakeAudioContext,
    AudioWorkletNode: class {
      constructor() {
        this.port = { onmessage: null };
        worklets.push(this);
      }
    },
    WebSocket: FakeSocket,
    AbortSignal: { timeout: () => undefined },
    performance: { now: () => 0 },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    Blob,
    URL,
    console,
    setTimeout: (fn, ms) => timers.push({ fn, ms, cleared: false }),
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    fetch: async (url, options = {}) => {
      requests.push({ url, method: options.method ?? "GET", body: options.body });
      if (url === "/api/config") return reply({ control: "own", sim: false, camera: false, voice, watch });
      const answer = answers[url.split("?")[0]];
      if (answer instanceof Error) throw answer;
      return typeof answer === "function" ? answer(options, url) : answer ?? reply({});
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
  return { page, element, requests, timers, fire, microphone: asked, worklets, sockets: FakeSocket.made };
}

/** マイクに音を流す（ページの worklet と同じく 1024 サンプルずつ）。 */
function hear({ worklets }, samples) {
  for (let i = 0; i < samples.length; i += 1024) worklets.at(-1).port.onmessage({ data: samples.subarray(i, i + 1024) });
}

const voiceSound = (seconds) => Float32Array.from({ length: Math.round(seconds * RATE) },
  (_, i) => 0.2 * Math.sin(2 * Math.PI * 220 * i / RATE));
const silence = (seconds) => new Float32Array(Math.round(seconds * RATE));

/** 言葉を言う：0.6 s の声と 1 s の静かさ。言い終わりの 0.8 s あとに、ページが区間を送る。 */
function speak(page) {
  hear(page, voiceSound(0.6));
  hear(page, silence(1));
}

const voicePosts = (requests) => requests.filter((r) => r.url.startsWith("/api/voice") && r.method === "POST");

test("the follow buttons work without follow_voice.js", async () => {
  const { element, requests, sockets, microphone } = loadPage({ voiceParts: false });
  await settle();
  const start = element("follow-start");
  assert.equal(start.disabled, false);

  start.click();                               // 追尾開始：立ってから始める
  await settle();
  assert.ok(requests.some((r) => r.url === "/api/stand" && r.method === "POST"));
  assert.equal(sockets.length, 1);
  assert.equal(sockets[0].url, "ws://localhost:8810/ws/follow");
  assert.equal(start.disabled, true);

  element("follow-stop").click();              // 止まる
  await settle();
  assert.equal(sockets[0].closed, true);
  assert.ok(requests.some((r) => r.url === "/api/rest" && r.method === "POST"));
  assert.equal(start.disabled, false);

  // マイクの欄は出すが、声の操作は使えないと出し、マイクは使わない
  assert.equal(element("talk").hidden, false);
  assert.equal(element("talk-title").textContent, "声の操作を使えません");
  assert.equal(element("talk-button").disabled, true);
  element("talk-button").click();
  await settle();
  assert.deepEqual(microphone, []);
  assert.ok(!requests.some((r) => r.url.startsWith("/api/voice")));
});

test("a follow_voice.js without some parts (an old cached one) leaves voice off and the buttons work", async () => {
  const used = ["VoiceSegmenter", "VoiceQueue", "StartGate", "wavBlob", "micTitle"];
  const partials = [
    ...used.map((name) => [`without ${name}`, (api) => ({ ...api, [name]: undefined })]),
    ["StartGate is not a function", (api) => ({ ...api, StartGate: {} })],
    ["an empty FollowVoice", () => ({})],
    ["FollowVoice is not an object", () => 42],
  ];
  for (const [label, voiceParts] of partials) {
    const { element, requests, sockets, microphone } = loadPage({ voiceParts });
    await settle();
    assert.equal(element("follow-mode").textContent, "実機", label);                 // 設定を読んだ
    assert.ok(requests.some((r) => r.url === "/api/position"), label);              // 位置を見始めた
    assert.equal(element("talk-title").textContent, "声の操作を使えません", label);
    assert.deepEqual(microphone, [], label);                                        // マイクは使わない
    assert.ok(!requests.some((r) => r.url.startsWith("/api/voice")), label);

    element("follow-start").click();
    await settle();
    assert.equal(sockets.length, 1, label);
    element("follow-stop").click();
    await settle();
    assert.equal(sockets[0].closed, true, label);
    assert.equal(element("follow-start").disabled, false, label);
  }
});

test("the page hides the microphone when voice is off and does not look at the model", async () => {
  for (const voiceParts of [true, false]) {
    const { element, microphone, requests } = loadPage({ voice: false, voiceParts });
    await settle();
    assert.equal(element("talk").hidden, true);
    assert.deepEqual(microphone, []);
    assert.ok(!requests.some((r) => r.url.startsWith("/api/voice")));
  }
});

// ---------------- 声の答えから、ページのボタンと同じことをする（follow.js のつなぎ） ----------------
const COME = { text: "来て", intent: "come", message: "Go2 が立ちました" };
const STOP = { text: "止まって", intent: "stop", message: "Go2 が座りました" };
const READY = { "/api/voice/state": () => reply({ state: "ready" }) };

test("a heard come starts following, and a heard stop only shows what the PC did", async () => {
  const answers = [COME, STOP, { text: "止まって", intent: null, message: "音声停止はオフです" }];
  const page = loadPage({ answers: { ...READY, "/api/voice": () => reply(answers.shift()) } });
  const { element, requests, sockets, microphone } = page;
  await settle();
  assert.equal(microphone.length, 1);
  assert.equal(element("talk-button").getAttribute("aria-pressed"), "true");
  assert.equal(element("talk-title").textContent, "聞き取り中");
  assert.equal(element("talk").dataset.model, "ready");

  speak(page);                                 // 「来て」：PC が立たせ、ページが追尾を始める
  await settle();
  const sent = voicePosts(requests);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "/api/voice");
  assert.equal(sent[0].body.type, "audio/wav");
  assert.equal(new DataView(await sent[0].body.arrayBuffer()).getUint32(24, true), 16000);   // 16 kHz の WAV
  assert.equal(sockets.length, 1);
  assert.equal(element("talk-sub").textContent, "「来て」");
  assert.equal(element("follow-status").textContent, "確認中…");   // 追尾開始のボタンと同じ

  speak(page);                                 // 「止まって」：PC が止めて座らせる（追尾の接続は PC が閉じる）
  await settle();
  assert.equal(voicePosts(requests).length, 2);
  assert.equal(element("follow-status").textContent, "Go2 が座りました");
  assert.equal(element("talk-title").textContent, "聞き取り中");

  const voiceStop = element("voice-stop-enabled");
  voiceStop.checked = false;
  voiceStop.dispatch("change");
  speak(page);
  await settle();
  assert.equal(voicePosts(requests).at(-1).url, "/api/voice?voice_stop=0");
  assert.equal(element("talk-title").textContent, "聞き取り中");

  element("talk-button").click();
  await settle();
  assert.equal(element("talk-button").getAttribute("aria-pressed"), "false");
  speak(page);
  await settle();
  assert.equal(voicePosts(requests).length, 3);
});

test("a come recorded before the stop button does not start following, and the PC is told", async () => {
  let answer;
  const page = loadPage({
    answers: { ...READY, "/api/voice": () => new Promise((resolve) => { answer = resolve; }) },
  });
  const { element, requests, sockets } = page;
  await settle();

  speak(page);                                 // 「来て」を送り、答えを待つ間に「止まる」を押す
  await settle();
  element("follow-stop").click();
  await settle();
  answer(reply(COME));
  await settle();
  assert.equal(sockets.length, 0);             // 追尾は始めない
  assert.equal(voicePosts(requests)[0].url, "/api/voice");

  hear(page, voiceSound(0.6));                 // 言っている間に「止まる」を押した「来て」
  element("follow-stop").click();
  await settle();
  hear(page, silence(1));
  await settle();
  assert.equal(voicePosts(requests)[1].url, "/api/voice?after_stop=1");   // PC にも、立たせないよう伝える
  answer(reply({ ...COME, message: "この画面からの追尾は停止しています" }, 409));
  await settle();
  assert.equal(sockets.length, 0);

  speak(page);                                 // 止めたあとに言った「来て」は始める
  await settle();
  assert.equal(voicePosts(requests)[2].url, "/api/voice");
  answer(reply(COME));
  await settle();
  assert.equal(sockets.length, 1);
});

test("a come said before the sit or lie-down button does not stand the Go2 up again", async () => {
  for (const button of ["follow-sit", "follow-lie-down"]) {
    let answer;
    const page = loadPage({
      answers: {
        ...READY,
        "/api/voice": () => new Promise((resolve) => { answer = resolve; }),
        "/api/sit": () => reply({ message: "Go2 が座りました" }),
        "/api/lie-down": () => reply({ message: "Go2 が伏せました" }),
      },
    });
    const { element, requests, sockets } = page;
    await settle();

    hear(page, voiceSound(0.6));               // 「来て」と言っている間に、座る（伏せる）を押す
    element(button).click();
    await settle();
    hear(page, silence(1));
    await settle();
    assert.equal(voicePosts(requests)[0].url, "/api/voice?after_stop=1", button);   // PC も立たせない
    answer(reply({ ...COME, message: "この画面からの追尾は停止しています" }, 409));
    await settle();
    assert.equal(sockets.length, 0, button);

    speak(page);                               // 座った（伏せた）あとに言った「来て」は始める
    await settle();
    assert.equal(voicePosts(requests)[1].url, "/api/voice", button);
    answer(reply(COME));
    await settle();
    assert.equal(sockets.length, 1, button);
  }
});

test("a come refused by the PC does not start following", async () => {
  const page = loadPage({
    answers: { ...READY, "/api/voice": () => reply({ ...COME, message: "追尾や立ち上がりが終わってから操作してください" }, 409) },
  });
  await settle();
  speak(page);
  await settle();
  assert.equal(page.sockets.length, 0);
  assert.equal(page.element("follow-status").textContent, "追尾や立ち上がりが終わってから操作してください");
});

test("an error answer only shows text and leaves the buttons alone", async () => {
  const page = loadPage({
    answers: { ...READY, "/api/voice": () => reply({ message: "音声が長すぎます（256 KiB まで）" }, 413) },
  });
  const { element, requests, sockets } = page;
  await settle();
  speak(page);
  await settle();
  assert.equal(element("talk-sub").textContent, "音声が長すぎます（256 KiB まで）");
  assert.equal(sockets.length, 0);
  assert.ok(!requests.some((r) => r.url === "/api/rest" || r.url === "/api/stand"));
  assert.equal(element("follow-start").disabled, false);
});

// ---------------- 音声認識のモデルが使えるか（GET /api/voice/state） ----------------
test("the microphone is not shown as listening until the model is ready, and is watched after", async () => {
  const states = ["loading", "loading", "ready", "loading"];
  const page = loadPage({ answers: { "/api/voice/state": () => reply({ state: states.shift() }) } });
  const { element, requests, timers, fire } = page;
  const polls = () => requests.filter((r) => r.url === "/api/voice/state").length;
  const next = () => timers.filter((t) => !t.cleared && (t.ms === 2000 || t.ms === 10000)).map((t) => t.ms);
  await settle();
  const title = element("talk-title");
  assert.equal(element("talk-button").getAttribute("aria-pressed"), "true");   // マイクは聞いている
  assert.equal(title.textContent, "音声認識を準備中…");                         // が、聞き取り中にしない
  assert.equal(element("talk").dataset.model, "loading");
  assert.equal(polls(), 1);
  assert.deepEqual(next(), [2000]);
  fire(2000);
  await settle();
  assert.equal(title.textContent, "音声認識を準備中…");
  fire(2000);
  await settle();
  assert.equal(title.textContent, "聞き取り中");
  assert.equal(element("talk").dataset.model, "ready");
  assert.deepEqual(next(), [10000]);           // 使えるようになっても 10 秒ごとに見る
  fire(10000);                                 // PC を起動し直して、モデルを読み直している
  await settle();
  assert.equal(title.textContent, "音声認識を準備中…");
  assert.deepEqual(next(), [2000]);
  assert.equal(polls(), 4);
});

test("the microphone says when the model cannot be used, and keeps looking", async () => {
  const states = ["failed", "loading", "ready"];
  const page = loadPage({ answers: { "/api/voice/state": () => reply({ state: states.shift() }) } });
  const { element, fire } = page;
  await settle();
  assert.equal(element("talk-title").textContent, "音声認識を使えません");
  assert.equal(element("talk").dataset.model, "failed");
  fire(2000);
  await settle();
  assert.equal(element("talk-title").textContent, "音声認識を準備中…");
  fire(2000);
  await settle();
  assert.equal(element("talk-title").textContent, "聞き取り中");
});

test("a voice answer that says the model is loading turns the microphone back at once", async () => {
  const MODEL_LOADING = "音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）";
  const page = loadPage({
    answers: { ...READY, "/api/voice": () => reply({ text: "", intent: null, message: MODEL_LOADING, model: "loading" }) },
  });
  const { element, timers, sockets } = page;
  const next = () => timers.filter((t) => !t.cleared && (t.ms === 2000 || t.ms === 10000)).map((t) => t.ms);
  await settle();
  assert.equal(element("talk-title").textContent, "聞き取り中");
  assert.deepEqual(next(), [10000]);
  speak(page);
  await settle();
  assert.equal(element("talk-title").textContent, "音声認識を準備中…");
  assert.equal(element("talk-sub").textContent, MODEL_LOADING);
  assert.deepEqual(next(), [2000]);            // 10 秒を待たずに、2 秒後に見る
  assert.equal(sockets.length, 0);
});

test("a failed look at the model does not stop the page, and it looks again", async () => {
  let calls = 0;
  const page = loadPage({
    answers: { "/api/voice/state": () => (++calls === 1 ? Promise.reject(new TypeError("offline")) : reply({ state: "ready" })) },
  });
  const { element, fire, sockets } = page;
  await settle();
  assert.equal(element("talk-title").textContent, "音声認識を準備中…");
  element("follow-start").click();             // ボタンはそのまま使える
  await settle();
  assert.equal(sockets.length, 1);
  fire(2000);
  await settle();
  assert.equal(element("talk-title").textContent, "聞き取り中");
});

test("turning the microphone off and on keeps the model status", async () => {
  const page = loadPage({ answers: READY });
  const { element } = page;
  await settle();
  const button = element("talk-button");
  button.click();                              // オフ
  await settle();
  assert.equal(button.getAttribute("aria-pressed"), "false");
  assert.equal(element("talk-title").textContent, "マイク オフ");
  hear(page, voiceSound(0.6));                 // オフの間は聞かない
  hear(page, silence(1));
  await settle();
  assert.equal(voicePosts(page.requests).length, 0);
  button.click();                              // オン
  await settle();
  assert.equal(button.getAttribute("aria-pressed"), "true");
  assert.equal(element("talk-title").textContent, "聞き取り中");
});

// ---------------- 見守りを重ねる ----------------
const click = (el, extra = {}) => {
  let prevented = false;
  el.dispatch("click", { button: 0, preventDefault: () => { prevented = true; }, ...extra });
  return prevented;
};

test("the watch link lays /watch over this page, so following keeps going", async () => {
  const { page, element, sockets } = loadPage({ voiceParts: false, watch: true });
  await settle();
  const link = element("watch-link");
  const view = element("watch-view");
  assert.equal(link.hidden, false);
  element("follow-start").click();
  await settle();
  assert.equal(sockets.length, 1);

  assert.equal(click(link), true);                // このページは離れない
  assert.equal(view.open, true);
  const frame = view.children[0];                 // 開くたびに作る <iframe>
  frame.contentWindow = {};
  assert.equal(frame.src, "/watch?embed=1");
  assert.equal(page.location.hash, "#watch");
  assert.equal(sockets[0].closed, false);         // 追尾は続く

  // 重ねた /watch のタブの名前（知らせ）を、このタブにも出す
  page.dispatch("message", { origin: "http://localhost:8810", source: frame.contentWindow,
    data: { type: "watch:title", title: "【お知らせ】倒れている可能性があります — 見守り" } });
  assert.equal(page.document.title, "【お知らせ】倒れている可能性があります — 見守り");

  // ほかのページからの知らせは聞かない
  page.dispatch("message", { origin: "http://example.com", source: frame.contentWindow, data: { type: "watch:close" } });
  page.dispatch("message", { origin: "http://localhost:8810", source: {}, data: { type: "watch:close" } });
  assert.equal(view.open, true);

  // 重ねた /watch の「追尾に戻る」
  page.dispatch("message", { origin: "http://localhost:8810", source: frame.contentWindow, data: { type: "watch:close" } });
  await settle();
  assert.equal(view.open, false);
  assert.deepEqual(view.children, []);            // 見えない間は映像を引かない（<iframe> ごと捨てる）
  page.dispatch("message", { origin: "http://localhost:8810", source: frame.contentWindow, data: { type: "watch:close" } });
  assert.equal(page.location.hash, "");
  assert.equal(page.document.title, undefined);   // 元の名前（にせの DOM では無し）
  assert.equal(sockets[0].closed, false);

  // ブラウザの戻るでも閉じる（ページは離れない）
  click(link);
  assert.equal(view.open, true);
  assert.notEqual(view.children[0], frame);       // 新しい <iframe>（同じものの src を替えると履歴が増える）
  page.history.back();
  await settle();
  assert.equal(view.open, false);
  assert.equal(page.location.hash, "");
  assert.equal(sockets[0].closed, false);

  // 中クリック・Ctrl を押したクリックは、ふつうに新しいタブで開く
  assert.equal(click(link, { ctrlKey: true }), false);
  assert.equal(click(link, { button: 1 }), false);
  assert.equal(view.open, false);
});

test("a page reloaded with #watch lays the watch over it again", async () => {
  const { page, element } = (() => {
    const loaded = loadPage({ voiceParts: false, watch: true });
    return loaded;
  })();
  page.location.hash = "#watch";                  // 設定を読む前に、#watch で開いたとする
  await settle();
  const view = element("watch-view");
  assert.equal(view.open, true);
  view.close();                                   // Esc：履歴は足していないので、#watch だけ消す
  assert.equal(page.location.hash, "");
  assert.equal(page.history.at, 0);
});

test("a cut connection brings the tracking page back over the watch", async () => {
  const { element, sockets } = loadPage({ voiceParts: false, watch: true });
  await settle();
  element("follow-start").click();
  await settle();
  click(element("watch-link"));
  assert.equal(element("watch-view").open, true);
  sockets[0].dispatch("close");                   // 「止まる」でなく切れた
  assert.equal(element("watch-view").open, false);
  assert.match(element("follow-status").textContent, /非常停止/);
});
