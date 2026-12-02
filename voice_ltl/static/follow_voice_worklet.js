/* 追尾のページの声の操作の AudioWorklet（follow.js が audioWorklet.addModule で読む）。
   マイクの音を 20 ms ごとの Float32Array（mono。複数のチャンネルは平均）にまとめ、
   メインのスレッドへ送る。区切りの切り出しはメイン（follow_voice.js の VoiceSegmenter）でする。 */
const FRAME_MS = 20;

class FollowVoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.size = Math.max(1, Math.round(sampleRate * FRAME_MS / 1000));
    this.frame = new Float32Array(this.size);
    this.filled = 0;
  }

  process(inputs) {
    const channels = inputs[0];
    if (!channels || channels.length === 0) return true;
    const length = channels[0].length;
    for (let i = 0; i < length; i++) {
      let sum = 0;
      for (const channel of channels) sum += channel[i];
      this.frame[this.filled++] = sum / channels.length;
      if (this.filled === this.size) {
        this.port.postMessage(this.frame, [this.frame.buffer]);
        this.frame = new Float32Array(this.size);
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("follow-voice-capture", FollowVoiceCapture);
