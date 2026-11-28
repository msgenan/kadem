// Kadem caller audio (contract section 2): PCM s16le mono 24 kHz in 20 ms chunks (480 samples).
// kadem-capture: microphone at the context rate (usually 48 kHz) -> low-pass -> 24 kHz Int16 chunks.
// kadem-playback: 24 kHz Int16 chunks from the edge -> context rate, with a small start buffer.

const PCM_RATE = 24000;
const CHUNK = 480;

// RBJ biquad low-pass; keeps the 2:1 decimation from folding high frequencies into speech.
function lowpass(rate, fc) {
  const w = (2 * Math.PI * fc) / rate, q = Math.SQRT1_2;
  const a = Math.sin(w) / (2 * q), c = Math.cos(w), a0 = 1 + a;
  return { b0: (1 - c) / 2 / a0, b1: (1 - c) / a0, b2: (1 - c) / 2 / a0,
           a1: (-2 * c) / a0, a2: (1 - a) / a0, x1: 0, x2: 0, y1: 0, y2: 0 };
}

class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / PCM_RATE;        // input samples per output sample
    this.f = lowpass(sampleRate, Math.min(10000, sampleRate * 0.4));
    this.t = 0;                               // position between `last` (0) and the next sample (1)
    this.last = 0;
    this.out = new Int16Array(CHUNK);
    this.n = 0;
    this.sumSq = 0;
  }

  emit(v) {
    const s = Math.max(-1, Math.min(1, v));
    this.out[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
    this.sumSq += s * s;
    if (this.n === CHUNK) {
      const level = Math.sqrt(this.sumSq / CHUNK);
      this.port.postMessage({ pcm: this.out.buffer, level }, [this.out.buffer]);
      this.out = new Int16Array(CHUNK);
      this.n = 0;
      this.sumSq = 0;
    }
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    const f = this.f;
    for (let i = 0; i < ch.length; i++) {
      const x = ch[i];
      const y = f.b0 * x + f.b1 * f.x1 + f.b2 * f.x2 - f.a1 * f.y1 - f.a2 * f.y2;
      f.x2 = f.x1; f.x1 = x; f.y2 = f.y1; f.y1 = y;
      while (this.t <= 1) {
        this.emit(this.last + (y - this.last) * this.t);
        this.t += this.step;
      }
      this.t -= 1;
      this.last = y;
    }
    return true;
  }
}

class PlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = PCM_RATE / sampleRate;        // 24 kHz samples per output sample
    this.queue = [];                          // Float32Array chunks at 24 kHz
    this.cur = null;
    this.idx = 0;                             // fractional read index into `cur`
    this.queued = 0;
    this.started = false;
    this.port.onmessage = (e) => {
      const pcm = new Int16Array(e.data);
      const f = new Float32Array(pcm.length);
      for (let i = 0; i < pcm.length; i++) f[i] = pcm[i] / 0x8000;
      if (this.queued > PCM_RATE * 2) return; // over 2 s behind: drop instead of drifting
      this.queue.push(f);
      this.queued += f.length;
    };
  }

  next() {
    while (!this.cur || this.idx >= this.cur.length) {
      if (this.cur) { this.idx -= this.cur.length; this.queued -= this.cur.length; }
      this.cur = this.queue.shift() || null;
      if (!this.cur) { this.started = false; this.idx = 0; return null; }
    }
    const i = Math.floor(this.idx), frac = this.idx - i;
    const a = this.cur[i];
    const b = i + 1 < this.cur.length ? this.cur[i + 1] : (this.queue.length ? this.queue[0][0] : a);
    this.idx += this.step;
    const v = a + (b - a) * frac;
    return v;
  }

  process(_inputs, outputs) {
    const out = outputs[0][0];
    if (!this.started && this.queued >= PCM_RATE * 0.06) this.started = true;
    for (let k = 0; k < out.length; k++) {
      const v = this.started ? this.next() : null;
      out[k] = v === null ? 0 : v;
    }
    return true;
  }
}

registerProcessor("kadem-capture", CaptureProcessor);
registerProcessor("kadem-playback", PlaybackProcessor);
