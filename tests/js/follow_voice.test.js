// 追尾のページの声の操作（voice_ltl/static/follow_voice.js）のテスト。ホストの node で回す：
//   node --test tests/js/
// 音は合成：静か = 振幅 0.001 の雑音、声 = 振幅 0.2 の 220 Hz の正弦波。
const test = require("node:test");
const assert = require("node:assert/strict");
const {
  VoiceSegmenter, VoiceQueue, StartGate, VoiceStatus, downsample, encodeWav, voiceAction, sendVoice,
  voiceStatusView, COME_MAX_AGE_MS, VOICE_BUSY, VOICE_MODEL_LOADING, VOICE_MODEL_FAILED,
} = require("../../voice_ltl/static/follow_voice.js");

const RATE = 48000;
const FRAME = RATE * 0.02;   // ページの AudioWorklet が送る 20 ms の塊

function random(seed) {      // 毎回同じ並びの乱数（テストを決まった結果にする）
  let s = seed >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

function quiet(seconds, amplitude = 0.001, seed = 1) {
  const next = random(seed);
  return Float32Array.from({ length: Math.round(seconds * RATE) }, () => (next() * 2 - 1) * amplitude);
}

function voice(seconds, amplitude = 0.2) {
  return Float32Array.from({ length: Math.round(seconds * RATE) },
    (_, i) => amplitude * Math.sin(2 * Math.PI * 220 * i / RATE));
}

// 振幅 amplitude の雑音（符号だけ乱数。RMS も amplitude で、既定のしきい値 0.015 を越える）
function hum(seconds, amplitude, seed = 2) {
  const next = random(seed);
  return Float32Array.from({ length: Math.round(seconds * RATE) }, () => (next() < 0.5 ? -amplitude : amplitude));
}

function join(...parts) {
  const out = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

// 区切りの長さ [s] の一覧。block の大きさの塊ずつ push する
function segments(samples, { block = FRAME, ...options } = {}) {
  const found = [];
  const segmenter = new VoiceSegmenter({ sampleRate: RATE, onSegment: (s) => found.push(s), ...options });
  for (let i = 0; i < samples.length; i += block) segmenter.push(samples.subarray(i, i + block));
  return found.map((s) => s.length / RATE);
}

function near(actual, expected, tolerance, what) {
  assert.ok(Math.abs(actual - expected) <= tolerance, `${what}: ${actual} (expected ${expected} ± ${tolerance})`);
}

test("silence makes no segment", () => {
  assert.deepEqual(segments(quiet(5)), []);
});

test("a 0.8 s voice makes one segment with about 300 ms pre-roll", () => {
  const found = segments(join(quiet(1), voice(0.8), quiet(1.5)));
  assert.equal(found.length, 1);
  near(found[0], 0.8 + 0.3 + 0.5, 0.06, "segment length");
});

test("the segment starts 300 ms before the voice", () => {
  const found = [];
  const segmenter = new VoiceSegmenter({ sampleRate: RATE, onSegment: (s) => found.push(s) });
  segmenter.push(join(quiet(1), voice(0.8), quiet(1.5)));
  const loud = found[0].findIndex((x) => Math.abs(x) > 0.01);
  near(loud / RATE, 0.3, 0.021, "pre-roll");
});

test("frames of any size give the same segment", () => {
  const sound = join(quiet(1), voice(0.8), quiet(1.5));
  assert.deepEqual(segments(sound, { block: 128 }), segments(sound));
});

test("a 0.1 s click is dropped", () => {
  // 塊の切れ目にちょうど合った 0.1 s（5 塊）。切れ目にかかると 6 塊（0.12 s）になって送る（docs/follow_voice.md）
  assert.deepEqual(segments(join(quiet(1), voice(0.1), quiet(1.5))), []);
});

// 20 ms ごとの RMS の並びから音を作る（塊ごとに、その RMS の hum）
function shaped(levels) {
  return join(...levels.map((level, i) => hum(0.02, level, 3 + i)));
}

// ふつうの速さの「来て」（say -v Kyoko "来て"）を Chrome の偽のマイクで聞かせ、自動の音量調整（AGC）が
// 落ち着いたあとにページの区切りが受けた 20 ms ごとの RMS。小さい「き」（0.06 s、0.009〜0.010）、
// ほぼ無音（0.06 s）、大きい「て」。測った「て」は 0.12 s（6 塊）だったが、塊の切れ目がずれると 0.10 s
// （5 塊）になるので、最後の 0.0245 の塊を抜いて 0.10 s にしてある（0.1 s の物音と同じ長さ）
const KITE = [0.0036, 0.0086, 0.0097, 0.0104, 0.0029, 0, 0.0025,
              0.0364, 0.1108, 0.1233, 0.1127, 0.0708, 0.0021, 0.0011, 0.0004];

test("a quick 来て is kept", () => {
  // 大きい部分は物音と同じ 0.1 s でも、前の小さい「き」があるので話した長さは 0.22 s
  const found = segments(join(quiet(1), shaped(KITE), quiet(1.5)));
  assert.equal(found.length, 1, `segments: ${found}`);
});

test("a quick 来て is kept with the frames cut anywhere", () => {
  for (const shift of [0.005, 0.01, 0.015]) {
    const found = segments(join(quiet(1 + shift), shaped(KITE), quiet(1.5)));
    assert.equal(found.length, 1, `shift ${shift} s: ${found}`);
  }
});

test("the small sounds around a voice do not lengthen the segment", () => {
  // 小さい音（しきい値の半分を越える）は話した長さに入れるだけで、区切りの始めと終わりは変えない
  const plain = segments(join(quiet(1), voice(0.8), quiet(1.5)));
  const soft = segments(join(quiet(1), voice(0.8), hum(0.3, 0.01), quiet(1.5)));
  assert.equal(soft.length, 1);
  near(soft[0], plain[0], 0.001, "segment length");
});

test("segmenter cuts at the max length", () => {
  // 10 s の声 → 4.0 s で 1 つ。続く声では次を始めず、静かになってからの声は次の区切りになる
  const found = segments(join(quiet(1), voice(10), quiet(2), voice(0.8), quiet(1.5)));
  assert.equal(found.length, 2, `segments: ${found}`);
  near(found[0], 4.0, 0.021, "cut segment");
  near(found[1], 1.6, 0.06, "next segment");
});

test("the threshold follows the noise floor", () => {
  // 振幅 0.02 の雑音（既定のしきい値 0.015 より大きい）が少しずつ大きくなって続いても区切らない
  const rising = hum(3, 1).map((x, i, all) => x * (0.001 + 0.019 * i / all.length));
  assert.deepEqual(segments(join(quiet(1), rising, hum(8, 0.02))), []);
  // 雑音の上の声は聞こえる
  const noisy = join(quiet(1), rising, hum(4, 0.02), voice(0.8).map((x, i) => x + (i % 2 ? 0.02 : -0.02)),
                     hum(1.5, 0.02));
  assert.equal(segments(noisy).length, 1);
});

// 歩いている Go2 の足音のような、短く繰り返す大きい音を重ねる（既定：40 ms・振幅 0.05 を 0.24 s ごと。
// phase で 20 ms の塊の切れ目とのずれを変える。ずれると 40 ms の音が 3 塊にかかり、区切りを始める）
function withSteps(samples, { length = 0.04, every = 0.24, level = 0.05, phase = 0 } = {}) {
  const next = random(9);
  return samples.map((x, i) => {
    const t = i / RATE - phase;
    return ((t % every) + every) % every < length ? x + (next() < 0.5 ? -level : level) : x;
  });
}

// 区切りの [送った時刻 s, 長さ s] の一覧（20 ms の塊ずつ push する）
function heard(samples) {
  const found = [];
  let now = 0;
  const segmenter = new VoiceSegmenter({
    sampleRate: RATE, onSegment: (s) => found.push([now, s.length / RATE]),
  });
  for (let i = 0; i < samples.length; i += FRAME) {
    now = Math.min(i + FRAME, samples.length) / RATE;
    segmenter.push(samples.subarray(i, i + FRAME));
  }
  return found;
}

test("a short sound in a pause does not split an utterance", () => {
  // 0.46 s の間（0.5 s に届かない）は、間に短い音があっても、次の声の出だしがあっても区切らない
  const pause = join(quiet(0.46), voice(0.6), quiet(1.5));
  assert.equal(heard(join(quiet(1), voice(0.6), pause)).length, 1, "plain pause");
  const blip = join(quiet(0.2), voice(0.04), quiet(0.24), voice(0.6), quiet(1.5));
  assert.equal(heard(join(quiet(1), voice(0.6), blip)).length, 1, "pause with a blip");
});

test("footsteps alone make no segment", () => {
  // 40 ms の足音は、塊の切れ目にどうかかっても 3 塊（60 ms）まで。区切りを始めても送らない
  for (const phase of [0, 0.005, 0.01, 0.015]) {
    assert.deepEqual(heard(withSteps(quiet(12), { phase })), [], `phase ${phase}`);
  }
  assert.deepEqual(heard(withSteps(quiet(12), { length: 0.06 })), [], "60 ms on the frames");
});

test("a stop said while walking is sent within about 1 s of its end", () => {
  // 足音が 0.5 s の静かさを途切れさせても、区切りは言い終わりの 0.5 s あとに終わる（4 s まで待たない）
  for (const phase of [0, 0.01]) {
    const found = heard(withSteps(join(quiet(3), voice(0.8), quiet(4)), { phase }));
    assert.equal(found.length, 1, `phase ${phase}: ${JSON.stringify(found)}`);
    const [at, length] = found[0];
    assert.ok(at >= 3.8 + 0.5 - 0.02 && at <= 3.8 + 1.0, `phase ${phase}: sent at ${at} s`);
    assert.ok(length >= 0.8 + 0.5, `phase ${phase}: segment length ${length}`);   // 声が丸ごと入っている
  }
});

test("speech after a max-length cut is not lost while walking", () => {
  // 5 s 話し続けて 4 s で切ったあとも、足音の中で言った「止まって」を聞く
  for (const phase of [0, 0.01]) {
    const found = heard(withSteps(join(quiet(1), voice(5), quiet(3), voice(0.8), quiet(3)), { phase }));
    assert.equal(found.length, 2, `phase ${phase}: ${JSON.stringify(found)}`);
    near(found[0][1], 4.0, 0.021, `phase ${phase}: cut segment`);
    const [at] = found[1];
    assert.ok(at >= 9.8 + 0.5 - 0.02 && at <= 9.8 + 1.0, `phase ${phase}: sent at ${at} s`);
  }
});

test("a max-length cut does not leave the segmenter deaf while a beeping sound goes on", () => {
  // 0.5 s ごとの 0.1 s の音（足音より長い）は、0.5 s の静かさを作らない。区切りは 4 s で切れ、
  // 切ったあとは 1 s で聞き直す（静かになるのを待ち続けない）
  const found = heard(withSteps(quiet(14), { length: 0.1, every: 0.5, level: 0.1 }));
  assert.ok(found.length >= 3, `segments: ${JSON.stringify(found)}`);
  for (let i = 1; i < found.length; i++) {
    near(found[i - 1][1], 4.0, 0.021, `segment ${i}`);
    assert.ok(found[i][0] - found[i - 1][0] <= 4.0 + 1.0 + 0.5 + 0.02, `segments: ${JSON.stringify(found)}`);
  }
});

test("reset forgets a half-heard voice", () => {
  const found = [];
  const segmenter = new VoiceSegmenter({ sampleRate: RATE, onSegment: (s) => found.push(s) });
  segmenter.push(join(quiet(1), voice(0.8)));
  segmenter.reset();
  segmenter.push(quiet(1.5));
  assert.deepEqual(found, []);
});

test("encodeWav writes a 16 kHz mono 16-bit header and clips", () => {
  const buffer = encodeWav(Float32Array.from([0, 0.5, -0.5, 1.5, -1.5]));
  assert.ok(buffer instanceof ArrayBuffer);
  assert.equal(buffer.byteLength, 44 + 5 * 2);
  const view = new DataView(buffer);
  const text = (at, n) => String.fromCharCode(...new Uint8Array(buffer, at, n));
  assert.equal(text(0, 4), "RIFF");
  assert.equal(view.getUint32(4, true), 36 + 10);
  assert.equal(text(8, 4), "WAVE");
  assert.equal(text(12, 4), "fmt ");
  assert.equal(view.getUint32(16, true), 16);       // fmt の長さ
  assert.equal(view.getUint16(20, true), 1);        // PCM
  assert.equal(view.getUint16(22, true), 1);        // mono
  assert.equal(view.getUint32(24, true), 16000);    // 16 kHz
  assert.equal(view.getUint32(28, true), 32000);    // byte/s
  assert.equal(view.getUint16(32, true), 2);        // byte/サンプル
  assert.equal(view.getUint16(34, true), 16);       // 16 bit
  assert.equal(text(36, 4), "data");
  assert.equal(view.getUint32(40, true), 10);
  const pcm = [0, 1, 2, 3, 4].map((i) => view.getInt16(44 + 2 * i, true));
  assert.equal(pcm[0], 0);
  near(pcm[1], 16384, 1, "0.5");
  near(pcm[2], -16384, 1, "-0.5");
  assert.equal(pcm[3], 32767);                      // 1.5 は 32767 で止める
  assert.equal(pcm[4], -32768);
  assert.equal(new DataView(encodeWav(new Float32Array(2), 8000)).getUint32(24, true), 8000);
});

test("downsample 48k to 16k keeps the length ratio", () => {
  const sound = voice(0.5);
  const low = downsample(sound, 48000, 16000);
  assert.equal(low.length, sound.length / 3);
  assert.equal(downsample(sound, 48000).length, sound.length / 3);       // 既定は 16 kHz
  assert.equal(downsample(new Float32Array(44100), 44100).length, 16000);  // 44.1 kHz の 1 s → 16000
  near(downsample(Float32Array.from({ length: 300 }, () => 0.25), 48000)[50], 0.25, 1e-6, "average");
  const peak = Math.max(...low);
  near(peak, 0.2, 0.01, "220 Hz keeps its amplitude");
  assert.equal(downsample(sound, 16000, 16000).length, sound.length);   // 上げはしない
});

test("stop always stops, and come starts only when the start button can be pressed", () => {
  assert.equal(voiceAction("stop", true), "stop");
  assert.equal(voiceAction("stop", false), "stop");
  assert.equal(voiceAction("come", true), "start");
  assert.equal(voiceAction(null, true), "none");
  assert.equal(voiceAction(undefined, true), "none");
});

test("come does nothing while a session runs", () => {
  // 追尾中・立ち上がり中・止めている間は開始ボタンが押せない → 始めない
  assert.equal(voiceAction("come", false), "busy");
});

test("a come heard too late does not start", () => {
  assert.equal(voiceAction("come", true, COME_MAX_AGE_MS), "start");
  assert.equal(voiceAction("come", true, COME_MAX_AGE_MS + 1), "late");
  assert.equal(voiceAction("stop", true, COME_MAX_AGE_MS + 1), "stop");   // 止めるのは遅くても止める
});

test("a come said before a stop does not start, even when its answer comes after", () => {
  // 言い始めてから答えが来るまでに止めた（停止ボタン・「止まって」・ページを閉じた）か、開始ボタンが
  // 押せない間（追尾中・立ち上がり中）があった → いまは押せても始めない
  assert.equal(voiceAction("come", true, 1500, true), "blocked");
  assert.equal(voiceAction("come", false, 1500, true), "busy");
  assert.equal(voiceAction("come", true, COME_MAX_AGE_MS + 1, true), "blocked");
  assert.equal(voiceAction("stop", true, 1500, true), "stop");               // 止めるのはいつでも止める
  assert.equal(voiceAction("come", true, 1500, false), "start");
  assert.equal(voiceAction("come", true, 1500), "start");                    // 既定は「何もなかった」
});

// ページの StartGate：時計は手で進める（ms）。「来て」は 100〜900 ms に言い、答えはそのあとに来る
function gate() {
  const clock = { now: 0 };
  return { clock, gate: new StartGate(() => clock.now) };
}

test("a come starts when the start button could be pressed all along", () => {
  const { clock, gate: g } = gate();
  clock.now = 50;
  g.update(true);                 // 押せるまま（何度伝えても同じ）
  clock.now = 1600;
  g.update(true);
  assert.equal(g.canStart, true);
  assert.equal(g.action("come", 100, 900), "start");
  assert.equal(g.action(null, 100, 900), "none");
});

test("a start button blocked before the come was said does not matter", () => {
  const { clock, gate: g } = gate();
  clock.now = 10;
  g.update(false);                // 立ち上がり中
  clock.now = 60;
  g.update(true);                 // 立ち終わった（言い始めの前）
  clock.now = 1600;
  assert.equal(g.action("come", 100, 900), "start");
});

test("a come said while following does not start after a stop", () => {
  const { clock, gate: g } = gate();
  clock.now = 50;
  g.update(false);                // 追尾中に「来て」と言う
  clock.now = 1200;
  g.stopped();                    // 停止ボタン
  g.update(false);                // 止めている間
  clock.now = 1500;
  g.update(true);                 // 止め終わった
  clock.now = 1600;
  assert.equal(g.action("come", 100, 900), "blocked");
});

test("a come said before the stop button or a page hide does not start", () => {
  const { clock, gate: g } = gate();
  clock.now = 500;
  g.stopped();                    // 言っている間に停止ボタン（開始ボタンは押せたまま）
  clock.now = 1600;
  assert.equal(g.action("come", 100, 900), "blocked");
  clock.now = 2000;               // 次に言った「来て」は始める
  assert.equal(g.action("come", 1700, 1900), "start");
});

test("a come said while the Go2 stands up does not start after it stood up", () => {
  const { clock, gate: g } = gate();
  clock.now = 200;
  g.update(false);                // 「立たせる」を押した
  clock.now = 700;
  g.update(true);                 // 立った
  clock.now = 1600;
  assert.equal(g.action("come", 100, 900), "blocked");
});

test("a come is busy while the start button cannot be pressed, and late when its answer is slow", () => {
  const { clock, gate: g } = gate();
  clock.now = 1000;
  g.update(false);
  assert.equal(g.canStart, false);
  clock.now = 1600;
  assert.equal(g.action("come", 1100, 1500), "busy");
  clock.now = 2000;
  g.update(true);
  clock.now = 2100 + COME_MAX_AGE_MS + 1;
  assert.equal(g.action("come", 2100, 2100), "late");
});

test("a stop always stops, whatever the start button", () => {
  const { clock, gate: g } = gate();
  clock.now = 50;
  g.update(false);
  clock.now = 1600;
  assert.equal(g.action("stop", 100, 900), "stop");
  g.stopped();
  assert.equal(g.action("stop", 100, 900), "stop");
});

// 送るのを確かめるための VoiceQueue。send は送った区切りを覚え、done() で 1 つ目を送り終える
function sender() {
  const sent = [];
  const pending = [];
  const send = (segment) => new Promise((resolve, reject) => {
    sent.push(segment);
    pending.push({ resolve, reject });
  });
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const done = async (error = null) => {
    const next = pending.shift();
    if (error) next.reject(error);
    else next.resolve();
    await settle();
  };
  return { sent, send, done, settle };
}

test("segments heard while one is sent wait and go in order", async () => {
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send);
  queue.push("a");
  queue.push("b");
  queue.push("c");
  assert.deepEqual(sent, ["a"]);   // 1 つずつ
  await done();
  assert.deepEqual(sent, ["a", "b"]);
  await done();
  await done();
  assert.deepEqual(sent, ["a", "b", "c"]);
  queue.push("d");                 // 空いたら、すぐ送る
  assert.deepEqual(sent, ["a", "b", "c", "d"]);
});

test("a stop heard while sending is not dropped by later short sounds", async () => {
  // 送っている間（small で約 1.5 s）に言った「止まって」のあとに、咳や「あっ」が続いても捨てない
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send, 3);
  queue.push("来て");
  queue.push("止まって");
  queue.push("あっ");
  queue.push("咳");
  for (let i = 0; i < 4; i++) await done();
  assert.deepEqual(sent, ["来て", "止まって", "あっ", "咳"]);
});

test("a full queue drops its oldest waiting segment, so a stop at its end is sent", async () => {
  // 待てるのは 3 つまで。それより来たら、待っている中のいちばん古いものを捨てる（いまの言葉を優先する）
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send, 3);
  for (const segment of ["物音1", "物音2", "物音3", "止まって", "咳"]) queue.push(segment);
  for (let i = 0; i < 4; i++) await done();
  assert.deepEqual(sent, ["物音1", "物音3", "止まって", "咳"]);
});

test("a stop is dropped only when three newer segments wait before it is sent", async () => {
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send, 3);
  for (const segment of ["来て", "止まって", "あっ", "咳", "拍手"]) queue.push(segment);
  for (let i = 0; i < 4; i++) await done();
  assert.deepEqual(sent, ["来て", "あっ", "咳", "拍手"]);
});

test("a failed send does not stop the queue", async () => {
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send);
  queue.push("a");
  queue.push("b");
  await done(new Error("network"));
  assert.deepEqual(sent, ["a", "b"]);
  await done();
  queue.push("c");
  assert.deepEqual(sent, ["a", "b", "c"]);
});

// ---------------- 声の答えからページがすること（sendVoice）と、声の欄（VoiceStatus） ----------------
// follow.js が sendVoice に渡すページ。したことを覚える。時計は手で進める（ms）
function voicePage({ status = 200, answer = {}, canStart = true, fail = null, badJson = false } = {}) {
  const clock = { now: 0 };
  const gate = new StartGate(() => clock.now);
  gate.update(canStart);
  const did = { started: 0, stopped: 0, busy: 0, heard: [], posted: [], model: [] };
  const page = {
    gate,
    post: async (body) => {
      did.posted.push(body);
      if (fail) throw fail;
      return { ok: status >= 200 && status < 300, status,
               json: async () => { if (badJson) throw new SyntaxError("not JSON"); return answer; } };
    },
    startFollowing: () => { did.started++; },
    stopFollowing: () => { did.stopped++; },
    showHeard: (text) => { did.heard.push(text); },
    showBusy: () => { did.busy++; },
    showModel: (state) => { did.model.push(state); },
  };
  clock.now = 1600;   // 区切りは 100〜900 ms、答えは 1600 ms
  return { clock, page, did };
}

const SEGMENT = { samples: new Float32Array(4800), rate: 48000, startedAt: 100, endedAt: 900 };

test("sendVoice posts a 16 kHz WAV and says it is checking", async () => {
  const { page, did } = voicePage({ answer: { text: "はい", command: null, message: "反応する言葉ではありませんでした" } });
  assert.equal(await sendVoice(page, SEGMENT), "none");
  assert.equal(did.posted.length, 1);
  assert.equal(did.posted[0].byteLength, 44 + 1600 * 2);   // 0.1 s を 16 kHz・16 bit に
  assert.equal(new DataView(did.posted[0]).getUint32(24, true), 16000);
  assert.deepEqual(did.heard, ["聞き取った声を確かめています…",
                               "聞き取った言葉：「はい」 → 反応する言葉ではありませんでした"]);
  assert.equal(did.started + did.stopped + did.busy, 0);
});

test("a come answer starts following only when the start button can be pressed", async () => {
  const come = { text: "来て", command: "come", message: "「来て」を聞き取りました" };
  let { page, did } = voicePage({ answer: come });
  assert.equal(await sendVoice(page, SEGMENT), "start");
  assert.deepEqual([did.started, did.stopped, did.busy], [1, 0, 0]);
  assert.equal(did.heard.at(-1), "聞き取った言葉：「来て」 → 追尾の開始を指示しました");

  ({ page, did } = voicePage({ answer: come, canStart: false }));   // 追尾中・立ち上がり中
  assert.equal(await sendVoice(page, SEGMENT), "busy");
  assert.deepEqual([did.started, did.stopped, did.busy], [0, 0, 1]);
  assert.equal(did.heard.at(-1), "聞き取った言葉：「来て」 → 追尾は始めませんでした");

  let clock;
  ({ clock, page, did } = voicePage({ answer: come }));
  clock.now = 500;
  page.gate.stopped();                                              // 言っている間に停止ボタン
  clock.now = 1600;
  assert.equal(await sendVoice(page, SEGMENT), "blocked");
  assert.deepEqual([did.started, did.stopped, did.busy], [0, 0, 0]);

  ({ clock, page, did } = voicePage({ answer: come }));
  clock.now = 900 + COME_MAX_AGE_MS + 1;                            // 答えが遅すぎた
  assert.equal(await sendVoice(page, SEGMENT), "late");
  assert.deepEqual([did.started, did.stopped, did.busy], [0, 0, 0]);
});

test("a stop answer calls stopFollowing, whatever the start button", async () => {
  const stop = { text: "止まって", command: "stop", message: "「止まって」で止めました" };
  for (const canStart of [true, false]) {
    const { page, did } = voicePage({ answer: stop, canStart });
    assert.equal(await sendVoice(page, SEGMENT), "stop");
    assert.deepEqual([did.started, did.stopped, did.busy], [0, 1, 0]);
    assert.equal(did.heard.at(-1), "聞き取った言葉：「止まって」 → 「止まって」で止めました");
  }
});

test("error answers only show text", async () => {
  const cases = [
    [{ status: 503, answer: { message: "声の操作は使えません" } }, "声を確かめられませんでした（声の操作は使えません）"],
    [{ status: 413, badJson: true }, "声を確かめられませんでした（413）"],
    [{ status: 500, answer: { command: "stop", text: "止まって" } }, "声を確かめられませんでした（500）"],
    [{ status: 500, answer: { command: "come", text: "来て" } }, "声を確かめられませんでした（500）"],
    [{ fail: new TypeError("Failed to fetch") }, "声を PC に送れませんでした"],
  ];
  for (const [options, shown] of cases) {
    const { page, did } = voicePage(options);
    assert.equal(await sendVoice(page, SEGMENT), "error", shown);
    assert.equal(did.heard.at(-1), shown);
    assert.deepEqual([did.started, did.stopped, did.busy], [0, 0, 0], shown);
    assert.deepEqual(did.model, [], shown);
  }
});

test("an answer that says the model is loading or failed shows text and turns the model status back", async () => {
  // PC がまだ・もう文字にできない（200 の error。voice_ltl/voice_command.py の MODEL_LOADING・
  // HEAR_FAILED）。動かさず、文を出し、声の欄のモデルの様子を戻す（PC を起動し直したときなど）
  const cases = [
    ["音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）", "loading"],
    ["聞き取れませんでした（音声認識を準備できません）", "failed"],
  ];
  for (const [error, model] of cases) {
    const { page, did } = voicePage({ answer: { text: "", command: null, error, message: error } });
    assert.equal(await sendVoice(page, SEGMENT), "none");
    assert.equal(did.heard.at(-1), `聞き取った言葉：（言葉なし） → ${error}`);
    assert.deepEqual([did.started, did.stopped, did.busy], [0, 0, 0]);
    assert.deepEqual(did.model, [model]);
  }
  // ほかの答えでは、モデルの様子は変えない
  for (const answer of [{ text: "来て", command: "come", message: "「来て」を聞き取りました" },
                        { text: "止まって", command: "stop", message: "「止まって」で止めました" },
                        { text: "", command: null, error: "ほかのエラー", message: "ほかのエラー" },
                        { text: "はい", command: null, message: "反応する言葉ではありませんでした" }]) {
    const { page, did } = voicePage({ answer });
    await sendVoice(page, SEGMENT);
    assert.deepEqual(did.model, [], JSON.stringify(answer));
  }
});

// 声の欄。タイマーは手で動かす
function board() {
  const shown = [];
  const timers = [];
  const status = new VoiceStatus((text, state) => shown.push([text, state]), {
    busyMs: 5000,
    setTimer: (fn, ms) => timers.push({ fn, ms, cleared: false }) - 1,
    clearTimer: (id) => { if (timers[id]) timers[id].cleared = true; },
  });
  const fire = () => {
    for (const t of timers.splice(0)) if (!t.cleared) t.fn();
  };
  return { status, shown, timers, fire };
}

test("busy shows for 5 s, then the microphone status comes back", () => {
  const { status, shown, timers, fire } = board();
  status.model("ready");
  status.mic("聞いています", "listening");
  assert.deepEqual(shown.at(-1), ["聞いています", "listening"]);
  status.busy();
  assert.deepEqual(shown.at(-1), [VOICE_BUSY, "busy"]);
  assert.equal(timers.at(-1).ms, 5000);
  status.busy();                              // 2 回目は延ばすだけ。戻す先は「聞いています」のまま
  assert.deepEqual(shown.at(-1), [VOICE_BUSY, "busy"]);
  fire();
  assert.deepEqual(shown.at(-1), ["聞いています", "listening"]);
});

test("microphone news during busy replaces it at once and is kept", () => {
  const { status, shown, fire } = board();
  status.model("ready");
  status.mic("聞いています", "listening");
  status.busy();
  status.mic("マイクが使えません：マイクが外されました", "error");
  assert.deepEqual(shown.at(-1), ["マイクが使えません：マイクが外されました", "error"]);
  fire();                                     // 前の busy の時間切れは、何も戻さない
  assert.deepEqual(shown.at(-1), ["マイクが使えません：マイクが外されました", "error"]);
});

test("the voice status shows the model loading or failing while the microphone listens", () => {
  const listening = ["聞いています", "listening"];
  assert.match(VOICE_MODEL_LOADING, /モデルを読み込んでいます…/);
  // モデルを読めない理由はネットのほかにもある（置き場所・壊れたファイルなど）ので、ネットのせいだけにしない
  assert.equal(VOICE_MODEL_FAILED,
    "音声認識のモデルを読み込めません（初回はネットが要ります。詳しくは PC のログを見てください。話しかけると読み直します）");
  assert.deepEqual(voiceStatusView(listening, "ready"), listening);
  assert.deepEqual(voiceStatusView(listening, "loading"), [VOICE_MODEL_LOADING, "waiting"]);
  assert.deepEqual(voiceStatusView(listening, null), [VOICE_MODEL_LOADING, "waiting"]);   // まだ分からない
  assert.deepEqual(voiceStatusView(listening, "failed"), [VOICE_MODEL_FAILED, "error"]);
  // マイクの許可待ち・押す前・マイクのエラーは、そちらを先に出す
  for (const mic of [["マイクの許可を待っています…", "waiting"],
                     ["画面のどこかを押すと声の操作が始まります", "waiting"],
                     ["マイクが使えません：マイクが見つかりません", "error"]]) {
    for (const model of [null, "loading", "ready", "failed"]) assert.deepEqual(voiceStatusView(mic, model), mic);
  }
});

test("the voice status board turns green only when the model is ready", () => {
  const { status, shown, fire } = board();
  status.mic("聞いています", "listening");
  assert.deepEqual(shown.at(-1), [VOICE_MODEL_LOADING, "waiting"]);
  status.model("loading");
  assert.deepEqual(shown.at(-1), [VOICE_MODEL_LOADING, "waiting"]);
  status.model("failed");
  assert.deepEqual(shown.at(-1), [VOICE_MODEL_FAILED, "error"]);
  status.model("ready");
  assert.deepEqual(shown.at(-1), ["聞いています", "listening"]);
  status.busy();
  status.model("ready");                      // busy の間は busy のまま
  assert.deepEqual(shown.at(-1), [VOICE_BUSY, "busy"]);
  fire();
  assert.deepEqual(shown.at(-1), ["聞いています", "listening"]);
});
