/* 追尾のページの声の操作（「来て」「止まって」）の、DOM を使わない部分。ビルドなしの素の JS。
   ブラウザでは window.FollowVoice（follow.js より先に読む）、node（tests/js）では module.exports。

   - VoiceSegmenter：マイクの音（20 ms ごとの Float32Array）から、声の区切りを 1 つずつ切り出す。
     音の大きさ（RMS）がしきい値を startFrames 続けて越えたら話し始め、endSilenceMs 続けて
     下回ったら話し終わり。しきい値は max(threshold, 雑音の下限 × 3)。雑音の下限は、声でない
     塊の RMS の指数平均（係数 0.05）で追う。区切りには話し始めの前の preRollMs を付ける。
     話した長さ（区切りの中で、しきい値の半分を越える最初の塊から最後の塊まで）が minMs（120 ms）
     未満のもの（物音）は捨てる。半分で数えるのは、ふつうの速さの「来て」は大きい部分が「て」の
     0.10 s ほどしかなく（Kyoko の読み上げを Chrome の偽のマイクで聞かせて測った）、大きさだけでは
     0.1 s の物音と見分けられないため。前の小さい「き」と、声の消えぎわも長さに入れる（区切りの
     始めと終わりは、しきい値で決めたまま）。maxMs に届いたら切り、そのあとは
     静かになるまで次を始めない（その間の音は背景とみなして雑音の下限に入れる。テレビや
     機械の音が続いても、声の操作がずっと止まったままにならないように）。
   - VoiceQueue：区切りを 1 つずつ PC に送る。送っている間に来た区切りは、順に待たせる。
   - downsample・encodeWav：区切りを 16 kHz・16 bit・mono の WAV にする（POST /api/voice）。
   - voiceAction：PC の答え（command）から、ページがすることを決める。 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.FollowVoice = api;
}(typeof self !== "undefined" ? self : globalThis, function () {
  "use strict";

  const NOISE_RATE = 0.05;   // 雑音の下限の指数平均の係数（声でない塊ごと）
  const NOISE_FACTOR = 3;    // しきい値は雑音の下限のこの倍（と threshold の大きい方）
  const SOFT_RATIO = 0.5;    // 話した長さは、しきい値のこの倍を越える塊で数える
  // 「来て」は、言い終わりから答えが来るまでがこれより長ければ始めない [ms]
  // （モデルの読み込み中などで答えが遅れ、忘れたころに動き出さないように）
  const COME_MAX_AGE_MS = 10000;

  function rms(frame) {
    let sum = 0;
    for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
    return Math.sqrt(sum / frame.length);
  }

  function concat(frames) {
    const out = new Float32Array(frames.reduce((n, f) => n + f.length, 0));
    let at = 0;
    for (const f of frames) {
      out.set(f, at);
      at += f.length;
    }
    return out;
  }

  class VoiceSegmenter {
    constructor({ sampleRate, onSegment, threshold = 0.015, startFrames = 3, preRollMs = 300,
                  endSilenceMs = 500, minMs = 120, maxMs = 4000, frameMs = 20 }) {
      if (!(sampleRate > 0)) throw new RangeError(`sampleRate must be positive: ${sampleRate}`);
      const frames = (ms) => Math.max(1, Math.round(ms / frameMs));
      this.onSegment = onSegment;
      this.threshold = threshold;
      this.startFrames = Math.max(1, startFrames);
      this.frameSize = Math.max(1, Math.round(sampleRate * frameMs / 1000));
      this.preRollFrames = Math.max(0, Math.round(preRollMs / frameMs));
      this.endSilenceFrames = frames(endSilenceMs);
      this.minFrames = frames(minMs);
      this.maxFrames = frames(maxMs);
      this.reset();
    }

    /** 聞きかけの区切りと雑音の下限を忘れ、はじめからにする。 */
    reset() {
      this.noise = 0;
      this.state = "idle";   // idle・speech・cooldown（maxMs で切った音が静まるのを待つ）
      this.preRoll = [];     // 話し始めの前の塊（preRollMs 分まで）
      this.pending = [];     // しきい値を越えた塊（startFrames に届くまで）
      this.segment = [];
      this.silent = 0;       // 続けて下回った塊の数
      this.partial = new Float32Array(this.frameSize);
      this.filled = 0;
    }

    /** マイクの音を足す。長さは問わない（中で frameMs ごとの塊にする）。 */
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
      const level = rms(frame);
      const loud = level > Math.max(this.threshold, this.noise * NOISE_FACTOR);
      if (!loud || this.state === "cooldown") this.noise += NOISE_RATE * (level - this.noise);

      if (this.state === "cooldown") {
        this.keep([frame]);
        this.silent = loud ? 0 : this.silent + 1;
        if (this.silent >= this.endSilenceFrames) {
          this.state = "idle";
          this.silent = 0;
        }
      } else if (this.state === "idle") {
        if (!loud) {
          this.keep([...this.pending, frame]);
          this.pending = [];
          return;
        }
        this.pending.push(frame);
        if (this.pending.length < this.startFrames) return;
        this.state = "speech";
        this.segment = [...this.preRoll, ...this.pending];
        this.silent = 0;
        this.preRoll = [];
        this.pending = [];
        if (this.segment.length >= this.maxFrames) this.finish("cooldown");
      } else {
        this.segment.push(frame);
        if (loud) {
          this.silent = 0;
        } else if (++this.silent >= this.endSilenceFrames) {
          this.finish("idle");
          return;
        }
        if (this.segment.length >= this.maxFrames) this.finish("cooldown");
      }
    }

    keep(frames) {
      this.preRoll.push(...frames);
      const extra = this.preRoll.length - this.preRollFrames;
      if (extra > 0) this.preRoll.splice(0, extra);
    }

    finish(next) {
      const { segment } = this;
      const spoken = this.spoken(segment);
      this.state = next;
      this.segment = [];
      this.silent = 0;
      this.preRoll = [];
      this.keep(segment);   // 区切りの終わりが、次の区切りの前の余白になる
      if (spoken >= this.minFrames) this.onSegment(concat(segment));
    }

    /** 話した長さ [塊]：しきい値の半分を越える最初の塊から最後の塊まで（間の静かな塊も数える）。 */
    spoken(frames) {
      const soft = Math.max(this.threshold, this.noise * NOISE_FACTOR) * SOFT_RATIO;
      let first = -1, last = -1;
      frames.forEach((frame, i) => {
        if (rms(frame) <= soft) return;
        if (first < 0) first = i;
        last = i;
      });
      return first < 0 ? 0 : last - first + 1;
    }
  }

  /** 区切りを 1 つずつ送る（send(segment) は Promise）。送っている間に来た区切りは順に待たせ、
      送り終えたら次を送る。待てるのは limit まで：それより来たら、待っている中のいちばん新しい
      ものと入れ替える（先に来たものは残す。送っている間に言った「止まって」を、あとの物音や
      咳で捨てないように。いちばん新しいものも必ず送る）。send の失敗は send が画面に出す。 */
  class VoiceQueue {
    constructor(send, limit = 3) {
      this.send = send;
      this.limit = Math.max(1, limit);
      this.waiting = [];
      this.sending = false;
    }

    push(segment) {
      if (!this.sending) {
        this.run(segment);
      } else if (this.waiting.length < this.limit) {
        this.waiting.push(segment);
      } else {
        this.waiting[this.waiting.length - 1] = segment;
      }
    }

    async run(first) {
      this.sending = true;
      for (let segment = first; segment !== undefined; segment = this.waiting.shift()) {
        try {
          await this.send(segment);
        } catch {
          // 送れなかったことは send が出す。次の区切りは送る
        }
      }
      this.sending = false;
    }
  }

  /** from [Hz] の音を to [Hz] に、平均をとって間引く。上げはしない（to >= from なら写すだけ）。 */
  function downsample(samples, from, to = 16000) {
    if (!(from > 0) || !(to > 0)) throw new RangeError(`bad sample rates: ${from} → ${to}`);
    if (to >= from) return Float32Array.from(samples);
    const ratio = from / to;
    const out = new Float32Array(Math.floor(samples.length * to / from));
    for (let i = 0; i < out.length; i++) {
      const start = Math.floor(i * ratio);
      const end = Math.min(samples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
      let sum = 0;
      for (let j = start; j < end; j++) sum += samples[j];
      out[i] = sum / (end - start);
    }
    return out;
  }

  /** RIFF の WAV（PCM 16 bit・mono）。-1〜1 の外は端で止める。 */
  function encodeWav(samples, sampleRate = 16000) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const text = (at, s) => {
      for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i));
    };
    text(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, "WAVE");
    text(12, "fmt ");
    view.setUint32(16, 16, true);              // fmt の長さ
    view.setUint16(20, 1, true);               // PCM
    view.setUint16(22, 1, true);               // mono
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);  // byte/s
    view.setUint16(32, 2, true);               // byte/サンプル
    view.setUint16(34, 16, true);              // bit/サンプル
    text(36, "data");
    view.setUint32(40, samples.length * 2, true);
    for (let i = 0; i < samples.length; i++) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(44 + i * 2, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7FFF), true);
    }
    return buffer;
  }

  /** PC の答えの command から、ページがすること："stop"（停止ボタンと同じ）・"start"（開始ボタン
      と同じ）・"busy"（開始ボタンが押せない：追尾中・立ち上がり中・止めている間）・"blocked"（言い
      始めてから答えが来るまでに、止めたか、開始ボタンが押せない間があった）・"late"（「来て」の答えが
      遅すぎた）・"none"。canStart は開始ボタンがいま押せるか、ageMs は言い終わりからの時間、
      blockedSince は言い始めてから今までに止めたか開始ボタンが押せない間があったか。追尾中や
      立ち上がり中に言った「来て」が、止めたあとや立ち終わったあとに届いても始めない。 */
  function voiceAction(command, canStart, ageMs = 0, blockedSince = false) {
    if (command === "stop") return "stop";
    if (command !== "come") return "none";
    if (!canStart) return "busy";
    if (blockedSince) return "blocked";
    return ageMs > COME_MAX_AGE_MS ? "late" : "start";
  }

  return { VoiceSegmenter, VoiceQueue, downsample, encodeWav, voiceAction, COME_MAX_AGE_MS };
}));
