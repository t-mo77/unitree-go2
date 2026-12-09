/* 追尾のページの声の操作のうち、DOM を使わない部分。ビルドなしの素の JS。
   ブラウザでは window.FollowVoice（follow.js より先に読む）、node（tests/js）では module.exports。
   読めなかったときは、follow.js が声の操作だけを使わない（追尾のボタンはそのまま動く）。

   - VoiceSegmenter：マイクの音の大きさで話し始めと終わりを見つけ、声の区間を 1 つずつ切り出す。
   - wavBlob：区間の音を 16 kHz・16 bit・モノラルの WAV にする（POST /api/voice）。
   - VoiceQueue：区間を 1 つずつ送る。待たせるのは新しい 3 つまで。
   - StartGate：区間を録り始めてから止めたら、その区間の「来て」で追尾を始めない。
   - micTitle：マイクの欄の文。音声認識のモデルが使えるまでは「聞き取り中」にしない。 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.FollowVoice = api;
}(typeof self !== "undefined" ? self : globalThis, function () {
  "use strict";

  // 話し始めの音が欠けないよう、見つける前の preRollS 秒も区間に含める。
  const VAD = {
    rate: 16000,          // 送る音のサンプリング周波数 [Hz]
    frameMs: 20,          // 音の大きさを見る塊の長さ [ms]
    preRollS: 0.35,       // 話し始めより前に含める長さ [s]
    startMs: 80,          // 大きな音がこれだけ続いたら話し始め
    endMs: 800,           // 小さな音がこれだけ続いたら話し終わり（ゆっくり・間をあけて話す人に合わせる）
    minS: 0.3,            // これより短い区間は送らない
    maxS: 5.0,            // 区間の長さの上限（指示は短いので、長い会話は切る）
    ratio: 3.0,           // まわりの音（noise）の何倍で声とみなすか
    floor: 0.01,          // 声とみなす大きさの下限（RMS）
    // 大きな音がこれまでしか続かなければ、足音や物音とみなす [ms]。話している間のその塊は、
    // 話し終わりの待ちを戻さず、静かな時間にも数えない（歩く Go2 の足音で区間が切れなくならないように）
    impulseMs: 60,
    queue: 3,             // 送るのを待たせる区間の数の上限（それより来たら、いちばん古いものを捨てる）
  };

  function rms(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    return Math.sqrt(sum / frame.length);
  }

  /** マイクの音（長さは問わない）を frameMs ごとの塊にして、声の区間を切り出す。
      - 塊の大きさ（RMS）が max(floor, まわりの音 × ratio) を startMs 続けて越えたら話し始め。
        まわりの音は、話していない間の静かな塊で少しずつ合わせる。
      - 静かな塊が endMs 分たまったら話し終わり。大きな音が impulseMs までしか続かない塊（足音・物音）は
        待ちを戻さず、静かな塊にも数えない（言いかけの声の出だしで区間を切らない）。
      - maxS に届いたら切る。音が続いていれば、すぐ次の区間を始める（区間の終わりを次の前に含める）。
      - onStart() は話し始めに、onSegment(塊の配列) は区間の終わりに呼ぶ（minS + preRollS より短い区間は送らない）。 */
  class VoiceSegmenter {
    constructor({ sampleRate, onSegment, onStart = () => {}, vad = VAD }) {
      if (!(sampleRate > 0)) throw new RangeError(`sampleRate must be positive: ${sampleRate}`);
      const frames = (ms) => Math.max(1, Math.round(ms / vad.frameMs));
      this.rate = sampleRate;
      this.vad = vad;
      this.onSegment = onSegment;
      this.onStart = onStart;
      this.frameSize = Math.max(1, Math.round(sampleRate * vad.frameMs / 1000));
      this.preFrames = frames(vad.preRollS * 1000);
      this.startFrames = frames(vad.startMs);
      this.endFrames = frames(vad.endMs);
      this.maxFrames = frames(vad.maxS * 1000);
      this.impulseFrames = frames(vad.impulseMs);
      this.noise = 0.005;
      this.reset();
    }

    /** 聞きかけの区間を忘れる（まわりの音の大きさは覚えたまま）。 */
    reset() {
      this.speaking = false;
      this.loud = 0;        // 大きな音が続いている塊の数
      this.quiet = 0;       // 話し始めてからの、静かな塊の数
      this.pre = [];        // 話し始めより前の塊（preRollS 分まで）
      this.segment = [];
      this.partial = new Float32Array(this.frameSize);
      this.filled = 0;
    }

    push(samples) {
      for (let i = 0; i < samples.length;) {
        const n = Math.min(this.frameSize - this.filled, samples.length - i);
        this.partial.set(samples.subarray(i, i + n), this.filled);
        this.filled += n;
        i += n;
        if (this.filled === this.frameSize) {
          const frame = this.partial;
          this.partial = new Float32Array(this.frameSize);
          this.filled = 0;
          this.frame(frame);
        }
      }
    }

    frame(frame) {
      const vad = this.vad;
      const level = rms(frame);
      const loud = level > Math.max(vad.floor, this.noise * vad.ratio);
      if (loud) {
        this.loud++;
      } else {
        this.loud = 0;
        if (!this.speaking) this.noise += 0.05 * (level - this.noise);   // まわりの音の大きさに慣れる
      }

      if (this.speaking) {
        this.segment.push(frame);
        if (this.loud > this.impulseFrames) this.quiet = 0;   // 声（や長い音）が続いている
        else if (!loud) this.quiet++;                          // 足音のような短い音の塊は数えない
        if (this.quiet >= this.endFrames || this.segment.length >= this.maxFrames) this.finish();
        return;
      }
      this.pre.push(frame);
      if (this.pre.length > this.preFrames) this.pre.shift();
      if (this.loud >= this.startFrames) {
        this.speaking = true;
        this.quiet = 0;
        this.segment = this.pre;
        this.pre = [];
        this.onStart();
      }
    }

    finish() {
      const segment = this.segment;
      this.speaking = false;
      this.segment = [];
      this.quiet = 0;
      // 区間の終わりを次の区間の前に含める（maxS で切ったとき、切れ目の言葉が次の区間で欠けないように）。
      // loud は数え直さないので、音が続いていれば、次の塊ですぐ話し始めになる
      this.pre = segment.slice(-this.preFrames);
      const seconds = segment.length * this.frameSize / this.rate;
      if (seconds >= this.vad.minS + this.vad.preRollS) this.onSegment(segment);
    }
  }

  /** 区間の音を 16 kHz・16 bit・モノラルの WAV にする（区間ごとの平均で間引く）。 */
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

  /** 区間を 1 つずつ送る（send(item) は Promise）。送っている間に来た区間は、話した順に待たせる。
      待たせるのは limit まで：それより来たら、待っている中のいちばん古いものを捨てる（いまの言葉を
      優先する。物音や話し声が続いても、新しい「止まって」は送る）。送り終えて待ちが無くなったら
      onIdle() を呼ぶ。send の失敗は send が画面に出す。 */
  class VoiceQueue {
    constructor(send, { limit = VAD.queue, onIdle = () => {} } = {}) {
      this.send = send;
      this.limit = Math.max(1, limit);
      this.onIdle = onIdle;
      this.waiting = [];
      this.sending = false;
    }

    push(item) {
      if (!this.sending) {
        this.run(item);
        return;
      }
      if (this.waiting.length >= this.limit) this.waiting.shift();
      this.waiting.push(item);
    }

    async run(first) {
      this.sending = true;
      for (let item = first; item !== undefined; item = this.waiting.shift()) {
        try {
          await this.send(item);
        } catch {
          // 送れなかったことは send が出す。次の区間は送る
        }
      }
      this.sending = false;
      this.onIdle();
    }
  }

  /** 止める操作（「止まる」ボタン・「止まって」の答え・ページを閉じる）を数える。区間を録り始めるときに
      ticket() を受け取り、答えが来たら allows(ticket) で確かめる：その間に止めていれば、「来て」でも
      追尾を始めない（止めたあとに動き出さないように）。 */
  class StartGate {
    constructor() {
      this.stops = 0;
    }

    ticket() {
      return this.stops;
    }

    stopped() {
      this.stops++;
    }

    allows(ticket) {
      return ticket === this.stops;
    }
  }

  /** マイクの欄の文。on はマイクを聞いているか、model は音声認識のモデルの様子（GET /api/voice/state の
      "loading"・"ready"・"failed"。まだ分からなければ null）。モデルが使えるまでは「聞き取り中」にしない。 */
  function micTitle(on, model) {
    if (!on) return "マイク オフ";
    if (model === "ready") return "聞き取り中";
    return model === "failed" ? "音声認識を使えません" : "音声認識を準備中…";
  }

  return { VAD, VoiceSegmenter, VoiceQueue, StartGate, wavBlob, micTitle };
}));
