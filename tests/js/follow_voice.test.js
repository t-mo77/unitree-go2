// 追尾のページの声の操作の部品（voice_ltl/static/follow_voice.js）のテスト。ホストの node で回す：
//   node --test tests/js/
// 音は合成：静か = 振幅 0.001 の雑音、声 = 振幅 0.2 の 220 Hz の正弦波。
const test = require("node:test");
const assert = require("node:assert/strict");
const {
  VAD, VoiceSegmenter, VoiceQueue, StartGate, wavBlob, micTitle,
} = require("../../voice_ltl/static/follow_voice.js");

const RATE = 48000;
const CHUNK = 1024;   // ページの AudioWorklet（voice-worklet.js）が送る塊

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

// 振幅 amplitude の雑音（符号だけ乱数。RMS も amplitude）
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

/** 区間の一覧 [{ start: 話し始めた時刻 s, at: 送った時刻 s, length: 長さ s }]。block の大きさの塊ずつ push する。 */
function heard(samples, block = CHUNK) {
  const found = [];
  let now = 0, start = null;
  const segmenter = new VoiceSegmenter({
    sampleRate: RATE,
    onStart: () => { start = now; },
    onSegment: (chunks) => found.push({ start, at: now, length: chunks.reduce((n, c) => n + c.length, 0) / RATE }),
  });
  for (let i = 0; i < samples.length; i += block) {
    now = Math.min(i + block, samples.length) / RATE;
    segmenter.push(samples.subarray(i, i + block));
  }
  return found;
}

const lengths = (samples, block) => heard(samples, block).map((s) => s.length);

function near(actual, expected, tolerance, what) {
  assert.ok(Math.abs(actual - expected) <= tolerance, `${what}: ${actual} (expected ${expected} ± ${tolerance})`);
}

test("the values are main's voice detection", () => {
  assert.equal(VAD.startMs, 80);
  assert.equal(VAD.endMs, 800);
  assert.equal(VAD.maxS, 5.0);
  assert.equal(VAD.preRollS, 0.35);
  assert.equal(VAD.impulseMs, 60);
  assert.equal(VAD.queue, 3);
});

test("silence makes no segment", () => {
  assert.deepEqual(heard(quiet(5)), []);
});

test("a 0.8 s voice makes one segment with the pre-roll and the 0.8 s end wait", () => {
  const found = heard(join(quiet(1), voice(0.8), quiet(1.5)));
  assert.equal(found.length, 1);
  // 区間の前に 0.36 s（大きな音の最初の 80 ms を含む）、うしろに 0.8 s の静かさ
  near(found[0].length, 0.36 - 0.08 + 0.8 + 0.8, 0.03, "segment length");
  near(found[0].at, 1.8 + 0.8, 0.03, "sent at");
});

test("chunks of any size give the same segment", () => {
  const sound = join(quiet(1), voice(0.8), quiet(1.5));
  assert.deepEqual(lengths(sound, 128), lengths(sound));
  assert.deepEqual(lengths(sound, 4096), lengths(sound));
});

// 20 ms ごとの RMS の並びから音を作る（塊ごとに、その RMS の hum）
function shaped(levels) {
  return join(...levels.map((level, i) => hum(0.02, level, 3 + i)));
}

// ふつうの速さの「来て」（say -v Kyoko "来て"）を Chrome の偽のマイクで聞かせ、自動の音量調整（AGC）が
// 落ち着いたあとに受けた 20 ms ごとの RMS（PR #12 で測ったもの）。小さい「き」、ほぼ無音、大きい「て」。
// 「て」は 0.12 s だったが、最後の塊を抜いて 0.10 s にしてある（短い物音と同じ長さ）
const KITE = [0.0036, 0.0086, 0.0097, 0.0104, 0.0029, 0, 0.0025,
              0.0364, 0.1108, 0.1233, 0.1127, 0.0708, 0.0021, 0.0011, 0.0004];

test("a quick 来て is kept, with the chunks cut anywhere", () => {
  for (const shift of [0, 0.005, 0.01, 0.015]) {
    const found = heard(join(quiet(1 + shift), shaped(KITE), quiet(1.5)));
    assert.equal(found.length, 1, `shift ${shift} s: ${JSON.stringify(found)}`);
  }
});

// 歩いている Go2 の足音のような、短く繰り返す大きい音を重ねる（既定：40 ms・振幅 0.05 を 0.24 s ごと。
// phase で 20 ms の塊の切れ目とのずれを変える）
function withSteps(samples, { length = 0.04, every = 0.24, level = 0.05, phase = 0 } = {}) {
  const next = random(9);
  return samples.map((x, i) => {
    const t = i / RATE - phase;
    return ((t % every) + every) % every < length ? x + (next() < 0.5 ? -level : level) : x;
  });
}

test("footsteps alone make no segment", () => {
  // 40 ms の足音は、塊の切れ目にどうかかっても 3 塊（60 ms）まで。話し始め（80 ms）にならない
  for (const phase of [0, 0.005, 0.01, 0.015]) {
    assert.deepEqual(heard(withSteps(quiet(12), { phase })), [], `phase ${phase}`);
  }
  assert.deepEqual(heard(join(quiet(1), voice(0.06), quiet(2))), [], "a 60 ms click");
});

test("a stop said while walking is sent about 1 s after its end, not cut at 5 s", () => {
  // 足音が 0.8 s の静かさを途切れさせても、足音の塊は数えずに待つ。区間は言い終わりの 0.8 s 少しあとに終わる
  for (const phase of [0, 0.01]) {
    const found = heard(withSteps(join(quiet(3), voice(0.8), quiet(4)), { phase }));
    assert.equal(found.length, 1, `phase ${phase}: ${JSON.stringify(found)}`);
    const { at, length } = found[0];
    assert.ok(at >= 3.8 + 0.8 - 0.03 && at <= 3.8 + 1.3, `phase ${phase}: sent at ${at} s`);
    assert.ok(length < VAD.maxS - 1, `phase ${phase}: segment length ${length}`);
  }
});

test("a short sound in a pause does not split an utterance", () => {
  // 0.74 s の間（0.8 s に届かない）は、間に短い音があっても、次の声の出だしがあっても区切らない
  assert.equal(heard(join(quiet(1), voice(0.6), quiet(0.74), voice(0.6), quiet(1.5))).length, 1, "plain pause");
  const blip = join(quiet(0.3), voice(0.04), quiet(0.4), voice(0.6), quiet(1.5));
  assert.equal(heard(join(quiet(1), voice(0.6), blip)).length, 1, "pause with a blip");
});

test("a long voice is cut at 5 s and listening restarts at once", () => {
  const found = heard(join(quiet(1), voice(7), quiet(2)));
  assert.equal(found.length, 2, JSON.stringify(found));
  near(found[0].length, 5.0, 0.03, "cut segment");
  near(found[1].start, found[0].at, 0.03, "next segment starts at the cut");
  // 次の区間は、切った区間の終わり（0.36 s）を前に含める
  near(found[1].length, 0.36 + (1 + 7 - found[0].at) + 0.8, 0.05, "next segment");
});

test("speech after a 5 s cut is not lost while walking", () => {
  for (const phase of [0, 0.01]) {
    const found = heard(withSteps(join(quiet(1), voice(6), quiet(3), voice(0.8), quiet(3)), { phase }));
    assert.equal(found.length, 3, `phase ${phase}: ${JSON.stringify(found)}`);
    near(found[0].length, 5.0, 0.03, `phase ${phase}: cut segment`);
    const { at } = found[2];   // 足音の中で言った「止まって」
    assert.ok(at >= 10.8 + 0.8 - 0.03 && at <= 10.8 + 1.3, `phase ${phase}: sent at ${at} s`);
  }
});

test("the threshold follows the noise around", () => {
  // 振幅 0.02 の雑音（声とみなす下限 0.01 より大きい）が少しずつ大きくなって続いても区切らない
  const rising = hum(3, 1).map((x, i, all) => x * (0.001 + 0.019 * i / all.length));
  assert.deepEqual(heard(join(quiet(1), rising, hum(8, 0.02))), []);
  // 雑音の上の声は聞こえる
  const noisy = join(quiet(1), rising, hum(4, 0.02), voice(0.8).map((x, i) => x + (i % 2 ? 0.02 : -0.02)),
                     hum(1.5, 0.02));
  assert.equal(heard(noisy).length, 1);
});

test("reset forgets a half-heard voice", () => {
  const found = [];
  const segmenter = new VoiceSegmenter({ sampleRate: RATE, onSegment: (s) => found.push(s) });
  segmenter.push(join(quiet(1), voice(0.8)));
  assert.equal(segmenter.speaking, true);
  segmenter.reset();
  assert.equal(segmenter.speaking, false);
  segmenter.push(quiet(1.5));
  assert.deepEqual(found, []);
});

test("wavBlob writes a 16 kHz mono 16-bit WAV, averages down and clips", async () => {
  const blob = wavBlob([Float32Array.from([0, 0, 0, 0.5, 0.5, 0.5]), Float32Array.from([-0.5, -0.5, -0.5, 3, 3, 3])], 48000);
  assert.equal(blob.type, "audio/wav");
  const buffer = await blob.arrayBuffer();
  assert.equal(buffer.byteLength, 44 + 4 * 2);
  const view = new DataView(buffer);
  const text = (at, n) => String.fromCharCode(...new Uint8Array(buffer, at, n));
  assert.equal(text(0, 4), "RIFF");
  assert.equal(view.getUint32(4, true), 36 + 8);
  assert.equal(text(8, 4), "WAVE");
  assert.equal(text(12, 4), "fmt ");
  assert.equal(view.getUint16(20, true), 1);        // PCM
  assert.equal(view.getUint16(22, true), 1);        // モノラル
  assert.equal(view.getUint32(24, true), 16000);    // 16 kHz
  assert.equal(view.getUint32(28, true), 32000);    // byte/s
  assert.equal(view.getUint16(34, true), 16);       // 16 bit
  assert.equal(text(36, 4), "data");
  const pcm = [0, 1, 2, 3].map((i) => view.getInt16(44 + 2 * i, true));
  assert.deepEqual(pcm, [0, 16383, -16384, 32767]);   // 3 つずつの平均。1 を越えたら 1 で止める
});

// 送るのを確かめるための VoiceQueue。send は送った区間を覚え、done() で 1 つ目を送り終える
function sender() {
  const sent = [];
  const pending = [];
  const send = (item) => new Promise((resolve, reject) => {
    sent.push(item);
    pending.push({ resolve, reject });
  });
  const done = async (error = null) => {
    const next = pending.shift();
    if (error) next.reject(error);
    else next.resolve();
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { sent, send, done };
}

test("segments heard while one is sent wait and go in order, then the queue says it is idle", async () => {
  const { sent, send, done } = sender();
  let idle = 0;
  const queue = new VoiceQueue(send, { onIdle: () => { idle++; } });
  queue.push("a");
  queue.push("b");
  queue.push("c");
  assert.deepEqual(sent, ["a"]);   // 1 つずつ
  await done();
  assert.deepEqual(sent, ["a", "b"]);
  await done();
  assert.equal(idle, 0);
  await done();
  assert.deepEqual(sent, ["a", "b", "c"]);
  assert.equal(idle, 1);
  queue.push("d");                 // 空いたら、すぐ送る
  assert.deepEqual(sent, ["a", "b", "c", "d"]);
});

test("a stop heard while sending is not dropped by a few later sounds", async () => {
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send);
  for (const item of ["来て", "止まって", "あっ", "咳"]) queue.push(item);
  for (let i = 0; i < 4; i++) await done();
  assert.deepEqual(sent, ["来て", "止まって", "あっ", "咳"]);
});

test("a full queue drops its oldest waiting segment, so the newest is sent", async () => {
  // 待てるのは 3 つまで。それより来たら、待っている中のいちばん古いものを捨てる（いまの言葉を優先する）
  const { sent, send, done } = sender();
  const queue = new VoiceQueue(send);
  for (const item of ["物音1", "物音2", "物音3", "物音4", "止まって"]) queue.push(item);
  for (let i = 0; i < 4; i++) await done();
  assert.deepEqual(sent, ["物音1", "物音3", "物音4", "止まって"]);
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

test("the start gate refuses a come recorded before a stop", () => {
  const gate = new StartGate();
  const before = gate.ticket();          // 「来て」を録り始めた
  assert.equal(gate.allows(before), true);
  gate.stopped();                        // 「止まる」・「止まって」
  assert.equal(gate.allows(before), false);
  const after = gate.ticket();           // 止めたあとに言った「来て」は始める
  assert.equal(gate.allows(after), true);
  gate.stopped();
  gate.stopped();
  assert.equal(gate.allows(after), false);
});

test("the microphone title is not 聞き取り中 until the model is ready", () => {
  assert.equal(micTitle(false, "ready"), "マイク オフ");
  assert.equal(micTitle(false, null), "マイク オフ");
  assert.equal(micTitle(true, "ready"), "聞き取り中");
  assert.equal(micTitle(true, "loading"), "音声認識を準備中…");
  assert.equal(micTitle(true, null), "音声認識を準備中…");   // まだ分からない
  assert.equal(micTitle(true, "failed"), "音声認識を使えません");
});
