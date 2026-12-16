
class ReviewPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.phase = 0;
    this.buffer = new Int16Array(2048);
    this.index = 0;
    this.sum = 0;
    this.count = 0;
  }
  process(inputs) {
    for (const value of inputs[0]?.[0] || []) {
      this.sum += value;
      this.count++;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      const sample = Math.max(-1, Math.min(1, this.sum / this.count));
      this.buffer[this.index++] = sample * (sample < 0 ? 32768 : 32767);
      this.sum = this.count = 0;
      if (this.index === this.buffer.length) {
        this.port.postMessage(this.buffer.buffer, [this.buffer.buffer]);
        this.buffer = new Int16Array(2048);
        this.index = 0;
      }
    }
    return true;
  }
}
registerProcessor('review-pcm', ReviewPCM);
