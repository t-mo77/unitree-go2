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
const FollowVoice = require("../../voice_ltl/static/follow_voice.js");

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

function reply(data, status = 200) {
  return { ok: status < 400, status, json: async () => data, blob: async () => null };
}

const settle = async (times = 5) => {
  for (let i = 0; i < times; i++) await new Promise((resolve) => setImmediate(resolve));
};

/** follow.js を読み込んだページ。followVoice は window.FollowVoice（null なら読めなかった）。
    answers は URL ごとの答え（関数なら呼んだ値）。タイマーは覚えるだけで動かさない（run で動かす）。 */
function loadPage({ voice = true, followVoice = null, answers = {} } = {}) {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, new FakeElement(id));
    return elements.get(id);
  };
  const requests = [];
  const timers = [];
  const microphone = [];
  FakeSocket.made = [];
  const page = new Listeners();
  Object.assign(page, {
    document: { getElementById: element, hidden: false },
    location: { host: "localhost:8810" },
    navigator: {
      mediaDevices: {
        getUserMedia: (constraints) => {
          microphone.push(constraints);
          return new Promise(() => {});   // 許可を待ったまま
        },
      },
    },
    AudioWorkletNode: class {},
    WebSocket: FakeSocket,
    AbortSignal: { timeout: () => undefined },
    performance: { now: () => 0 },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    URL,
    console,
    setTimeout: (fn, ms) => timers.push({ fn, ms }),
    clearTimeout: () => {},
    fetch: async (url, options = {}) => {
      requests.push({ url, method: options.method ?? "GET", body: options.body });
      if (url === "/api/config") return reply({ control: "own", sim: false, camera: false, voice });
      const answer = answers[url];
      if (answer instanceof Error) throw answer;
      return typeof answer === "function" ? answer(options) : answer ?? reply({});
    },
  });
  page.window = page;
  if (followVoice) page.FollowVoice = followVoice;
  vm.createContext(page);
  vm.runInContext(PAGE_JS, page, { filename: "follow.js" });
  return { page, element, requests, timers, microphone, sockets: FakeSocket.made };
}

test("the follow buttons work without follow_voice.js", async () => {
  const { element, requests, sockets, microphone } = loadPage({ followVoice: null });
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
  const { element, microphone } = loadPage({ voice: false, followVoice: null });
  await settle();
  assert.equal(element("voice-area").hidden, true);
  assert.deepEqual(microphone, []);
});

test("with follow_voice.js the page asks for the microphone and the buttons work", async () => {
  const { element, microphone, sockets } = loadPage({ followVoice: FollowVoice });
  await settle();
  assert.equal(microphone.length, 1);
  assert.equal(element("voice-status").textContent, "マイクの許可を待っています…");
  element("follow-start").click();
  assert.equal(sockets.length, 1);
});
