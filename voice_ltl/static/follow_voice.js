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
     始めと終わりは、しきい値で決めたまま）。
     しきい値を続けて越えるのが IMPULSE_MS（60 ms、塊 3 つ）までの大きい音（歩く Go2 の足音・
     物音）は、話し終わりの待ちを戻さない（その塊は数えずに待ち続ける）。足音が 0.5 s の
     静かさを途切れさせても、区切りは言い終わりから静かな塊が endSilenceMs 分たまったところで
     終わる（足音の塊の分だけ遅れる）。また、塊 3 つより
     長く続けて越える音が 1 つも無い区切り（足音だけ）は送らない。40 ms の足音は、塊の切れ目に
     どうかかっても塊 3 つまで。もっと長い足音は区切りを延ばす（maxMs で切れる）。
     maxMs に届いたら切り、そのあとは静かになるまで、ただし COOLDOWN_MAX_MS（1 s）までは次を
     始めない（その間の音は背景とみなして雑音の下限に入れる。テレビや機械の音が続いても、声の
     操作がずっと止まったままにならないように。雑音の下限の 3 倍を越える音がくり返して
     静かにならなくても、1 s で聞き直す）。
   - VoiceQueue：区切りを 1 つずつ PC に送る。送っている間に来た区切りは、順に待たせる（新しい
     3 つまで）。
   - downsample・encodeWav：区切りを 16 kHz・16 bit・mono の WAV にする（POST /api/voice）。
   - voiceAction：PC の答え（command）から、ページがすることを決める。
   - StartGate：開始ボタンが押せるかと、最後に押せなかった時刻（か止めた時刻）を覚え、voiceAction に
     渡す（「来て」は、言い始めてから答えが来るまでずっと開始ボタンが押せて、止めてもいないときだけ
     始める）。
   - sendVoice：区切り 1 つを PC に送り、答えから StartGate・voiceAction で決めたことを、follow.js が
     渡す startFollowing・stopFollowing（開始・停止ボタンと同じ）でする。エラーの答えは文を出すだけ。
     PC のモデルがまだ・もう使えないという答えなら、声の欄を読み込み中・使えないに戻す。
   - VoiceStatus・voiceStatusView：声の欄。マイクが聞いていても、PC の音声認識のモデルが使えるまでは
     「読み込んでいます」「使えません」を出す（緑の「聞いています」にしない）。しばらくの「いまは
     始められません」を重ね、時間が来たら戻す。 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.FollowVoice = api;
}(typeof self !== "undefined" ? self : globalThis, function () {
  "use strict";

  const NOISE_RATE = 0.05;   // 雑音の下限の指数平均の係数（声でない塊ごと）
  const NOISE_FACTOR = 3;    // しきい値は雑音の下限のこの倍（と threshold の大きい方）
  const SOFT_RATIO = 0.5;    // 話した長さは、しきい値のこの倍を越える塊で数える
  const IMPULSE_MS = 60;     // 大きい音がこれまでしか続かなければ、足音や物音とみなす [ms]
  const COOLDOWN_MAX_MS = 1000;   // maxMs で切ったあと、次を始めないのはこれまで [ms]
  // 「来て」は、言い終わりから答えが来るまでがこれより長ければ始めない [ms]
  // （モデルの読み込み中などで答えが遅れ、忘れたころに動き出さないように）
  const COME_MAX_AGE_MS = 10000;
  const BUSY_MS = 5000;      // 「いまは始められません」を出しておく時間 [ms]
  const VOICE_BUSY = "いまは始められません（追尾中か、立ち上がり中か、停止を確かめている間です）";
  const VOICE_MODEL_LOADING = "音声認識のモデルを読み込んでいます…（読み終わるまで、声では操作できません）";
  const VOICE_MODEL_FAILED = "音声認識のモデルを読み込めません（初回はネットが要ります。詳しくは PC のログを見てください。話しかけると読み直します）";
  // PC の /api/voice の答えの error（voice_ltl/voice_command.py の MODEL_LOADING・HEAR_FAILED と同じ文。
  // tests/test_follow_voice.py で合わせている）から分かる、音声認識のモデルの様子
  const ANSWER_MODEL_STATES = new Map([
    ["音声認識のモデルを読み込んでいます（読み終わるまで、声では操作できません）", "loading"],
    ["聞き取れませんでした（音声認識を準備できません）", "failed"],
  ]);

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
      this.impulseFrames = frames(IMPULSE_MS);
      this.cooldownFrames = frames(COOLDOWN_MAX_MS);
      this.reset();
    }

    /** 聞きかけの区切りと雑音の下限を忘れ、はじめからにする。 */
    reset() {
      this.noise = 0;
      this.state = "idle";   // idle・speech・cooldown（maxMs で切った音が静まるのを待つ）
      this.preRoll = [];     // 話し始めの前の塊（preRollMs 分まで）
      this.pending = [];     // しきい値を越えた塊（startFrames に届くまで）
      this.segment = [];
      this.silent = 0;       // 声が続かなくなってからの、静かな塊の数（足音や物音の塊は数えない）
      this.run = 0;          // しきい値を続けて越えている塊の数
      this.longest = 0;      // 聞いている区切りの中で、いちばん長く続けて越えた塊の数
      this.cooled = 0;       // cooldown に入ってからの塊の数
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
      this.run = loud ? this.run + 1 : 0;
      // 声（や長い音）が続いているか。impulseFrames までの大きい音（足音・物音）は数えない
      const sounding = this.run > this.impulseFrames;

      if (this.state === "cooldown") {
        this.keep([frame]);
        if (sounding) this.silent = 0;
        else if (!loud) this.silent++;
        if (this.silent >= this.endSilenceFrames || ++this.cooled >= this.cooldownFrames) {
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
        this.longest = this.run;
        this.preRoll = [];
        this.pending = [];
        if (this.segment.length >= this.maxFrames) this.finish("cooldown");
      } else {
        this.segment.push(frame);
        this.longest = Math.max(this.longest, this.run);
        if (sounding) {
          this.silent = 0;
        } else if (!loud && ++this.silent >= this.endSilenceFrames) {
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
      const voiced = this.longest > this.impulseFrames;   // 足音や物音だけの区切りは送らない
      this.state = next;
      this.segment = [];
      this.silent = 0;
      this.longest = 0;
      this.cooled = 0;
      this.preRoll = [];
      this.keep(segment);   // 区切りの終わりが、次の区切りの前の余白になる
      if (voiced && spoken >= this.minFrames) this.onSegment(concat(segment));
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
      送り終えたら次を送る。待てるのは limit まで：それより来たら、待っている中のいちばん古い
      ものを捨てる（いまの言葉を優先する。いちばん新しいものは必ず送る。古い「来て」は、答えが
      遅れたとしてページがどうせ始めない）。「止まって」も、送るまでに limit より多く新しい区切りが
      来れば捨てる。send の失敗は send が画面に出す。 */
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
        this.waiting.shift();
        this.waiting.push(segment);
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

  /** 開始ボタンが押せるか（canStart）と、最後に押せなかった時刻、または止めた時刻（blockedAt）を
      覚える。ページは開始ボタンの押せる・押せないが変わりうるたびに update を、止めたとき（停止
      ボタン・「止まって」・ページを閉じる）に stopped を呼ぶ。now は時刻 [ms]（ページでは
      performance.now()）。 */
  class StartGate {
    constructor(now = () => performance.now()) {
      this.now = now;
      this.canStart = true;
      this.blockedAt = -Infinity;
    }

    /** 開始ボタンがいま押せるか。押せない間と、押せるようになった時刻を blockedAt に残す。 */
    update(canStart) {
      if (!this.canStart || !canStart) this.blockedAt = this.now();
      this.canStart = canStart;
    }

    stopped() {
      this.blockedAt = this.now();
    }

    /** PC の答えの command から、ページがすること（voiceAction）。区切りは startedAt に始まり
        endedAt に終わった（時刻は now と同じ ms）。 */
    action(command, startedAt, endedAt) {
      return voiceAction(command, this.canStart, this.now() - endedAt, this.blockedAt >= startedAt);
    }
  }

  /** 声の区切り 1 つ（{ samples, rate, startedAt, endedAt }、時刻は StartGate と同じ ms）を 16 kHz の
      WAV にして PC に送り（POST /api/voice）、答えからページがすることをする。follow.js の VoiceQueue が
      1 つずつ呼ぶ。page は follow.js が渡す：
      - post(body)：WAV を送る（fetch の Promise<Response>）
      - gate：StartGate
      - startFollowing()・stopFollowing()：開始ボタン・停止ボタンと同じこと
      - showHeard(text)：「聞き取った言葉」の欄に出す
      - showBusy()：「いまは始められません」をしばらく出す（VoiceStatus.busy）
      - showModel(state)：答えから、PC の音声認識のモデルがまだ・もう使えないと分かった（"loading"・
        "failed"。PC を起動し直して読み直しているときなど）。声の欄を戻す（VoiceStatus.model）
      返り値はしたこと（voiceAction の答え）。送れなかった・PC がエラー（200 番台でない）で答えたときは
      "error" で、文を出すだけ（答えに command があっても、始めも止めもしない）。 */
  async function sendVoice(page, { samples, rate, startedAt, endedAt }) {
    page.showHeard("聞き取った声を確かめています…");
    let response, result;
    try {
      const target = Math.min(16000, rate);
      response = await page.post(encodeWav(downsample(samples, rate, target), target));
      result = (await response.json().catch(() => null)) ?? {};
    } catch {
      page.showHeard("声を PC に送れませんでした");
      return "error";
    }
    if (!response.ok) {
      page.showHeard(`声を確かめられませんでした（${result.message ?? response.status}）`);
      return "error";
    }
    // HEAR_FAILED は、モデルは使えても文字にするときに例外が出たときにも返る。そのときは、ページが
    // 次に GET /api/voice/state を見たときに戻る
    const model = ANSWER_MODEL_STATES.get(result.error);
    if (model) page.showModel(model);
    const action = page.gate.action(result.command, startedAt, endedAt);
    const heard = result.text ? `「${result.text}」` : "（言葉なし）";
    let did = result.message ?? "反応する言葉ではありませんでした";
    switch (action) {
      case "stop":   // PC はもう止めている。ページも停止ボタンと同じことをする
        page.stopFollowing();
        break;
      case "start":   // 伏せているときは PC が断り、その文が上の状態の欄に出る
        did = "追尾の開始を指示しました";
        page.startFollowing();
        break;
      case "blocked":
        did = "言っている間か答えを待つ間に、止めたか追尾中・立ち上がり中だったので、追尾は始めませんでした";
        break;
      case "busy":
        did = "追尾は始めませんでした";
        page.showBusy();
        break;
      case "late":
        did = "答えが遅れたので、追尾は始めませんでした";
        break;
    }
    page.showHeard(`聞き取った言葉：${heard} → ${did}`);
    return action;
  }

  /** 声の欄に出す [文, 状態]。mic はマイクと音の処理の [文, 状態]、model は PC の音声認識のモデル
      （GET /api/voice/state の "loading"・"ready"・"failed"。まだ分からなければ null）。マイクが聞いて
      いる（"listening"）ときだけ、モデルが使えるまでその様子を出す（読み込み中・分からないときは待ちの
      見た目、使えないときはエラーの見た目）。マイクの許可待ち・押す前・マイクのエラーは、そちらを出す。 */
  function voiceStatusView(mic, model) {
    if (mic[1] !== "listening" || model === "ready") return mic;
    return model === "failed" ? [VOICE_MODEL_FAILED, "error"] : [VOICE_MODEL_LOADING, "waiting"];
  }

  /** 声の欄（#voice-status）に出す [文, 状態]。show(text, state) は follow.js が渡す（DOM に書く）。
      mic はマイクと音の処理の様子、model は PC の音声認識のモデル（voiceStatusView で合わせる）。
      busy は「いまは始められません」を busyMs だけ重ね、時間が来たらそのときの様子に戻す。busy の間に
      mic が変わったら、すぐそれを出す（busy はやめる）。 */
  class VoiceStatus {
    constructor(show, { busyMs = BUSY_MS, setTimer = (fn, ms) => setTimeout(fn, ms),
                        clearTimer = (id) => clearTimeout(id) } = {}) {
      this.show = show;
      this.busyMs = busyMs;
      this.setTimer = setTimer;
      this.clearTimer = clearTimer;
      this.micView = null;     // [文, 状態]
      this.modelState = null;  // "loading"・"ready"・"failed"（まだ分からなければ null）
      this.busyTimer = null;   // busy の間だけ
    }

    mic(text, state) {
      this.micView = [text, state];
      this.stopBusy();
      this.render();
    }

    model(state) {
      this.modelState = state;
      this.render();
    }

    busy() {
      this.stopBusy();
      this.busyTimer = this.setTimer(() => {
        this.busyTimer = null;
        this.render();
      }, this.busyMs);
      this.render();
    }

    stopBusy() {
      if (this.busyTimer === null) return;
      this.clearTimer(this.busyTimer);
      this.busyTimer = null;
    }

    render() {
      if (this.busyTimer !== null) this.show(VOICE_BUSY, "busy");
      else if (this.micView) this.show(...voiceStatusView(this.micView, this.modelState));
    }
  }

  return {
    VoiceSegmenter, VoiceQueue, StartGate, VoiceStatus, downsample, encodeWav, voiceAction, sendVoice,
    voiceStatusView, COME_MAX_AGE_MS, VOICE_BUSY, VOICE_MODEL_LOADING, VOICE_MODEL_FAILED,
  };
}));
