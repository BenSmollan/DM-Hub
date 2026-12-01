// AudioWorklet: mono Float32 at the context rate → 16 kHz PCM16 chunks of 100 ms.
// Shared by the DM's browser (served by Vite from /public) and the phone page.
class PCM16Downsampler extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0;          // read position (may be in [-1, 0): between `last` and block[0])
    this.last = 0;
    this.lp = 0;           // one-pole low-pass state (cheap anti-aliasing when downsampling)
    this.alpha = this.ratio > 1.01 ? Math.min(1, 2 * Math.PI * 7000 / sampleRate / (1 + 2 * Math.PI * 7000 / sampleRate)) : 1;
    this.buf = new Int16Array(1600);
    this.n = 0;
    this.sumsq = 0;
  }
  push(v) {
    v = Math.max(-1, Math.min(1, v));
    this.sumsq += v * v;
    this.buf[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
    if (this.n === this.buf.length) {
      const rms = Math.sqrt(this.sumsq / this.n);
      this.port.postMessage({ pcm: this.buf.buffer, rms }, [this.buf.buffer]);
      this.buf = new Int16Array(1600);
      this.n = 0;
      this.sumsq = 0;
    }
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    let ch = input[0];
    if (this.alpha < 1) {
      const f = new Float32Array(ch.length);
      for (let i = 0; i < ch.length; i++) { this.lp += this.alpha * (ch[i] - this.lp); f[i] = this.lp; }
      ch = f;
    }
    if (this.ratio === 1) { for (let i = 0; i < ch.length; i++) this.push(ch[i]); return true; }
    let p = this.pos;
    while (p + 1 < ch.length) {
      const i = Math.floor(p), f = p - i;
      const a = i < 0 ? this.last : ch[i];
      this.push(a + (ch[i + 1] - a) * f);
      p += this.ratio;
    }
    this.pos = p - ch.length;
    this.last = ch[ch.length - 1];
    return true;
  }
}
registerProcessor('pcm16-downsampler', PCM16Downsampler);
