// 追尾ページの聞き取り：マイクの音をそのまま主スレッドへ渡す（区切りは follow.js が決める）。
// 128 サンプルずつ届くので、まとめて約 1024 サンプルごとに送る。
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(1024);
    this.length = 0;
  }

  process(inputs) {
    const channel = inputs[0]?.[0];
    if (channel) {
      for (let i = 0; i < channel.length; i++) {
        this.buffer[this.length++] = channel[i];
        if (this.length === this.buffer.length) {
          this.port.postMessage(this.buffer);
          this.buffer = new Float32Array(1024);
          this.length = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("capture", Capture);
