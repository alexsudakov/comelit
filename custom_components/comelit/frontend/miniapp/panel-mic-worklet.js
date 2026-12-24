/* Panel-only capture bridge. The existing viewer owns mic authorization,
 * resampling and transport. Output stays silent; no recording or playback. */
class ComelitPanelMicProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.generation = 0;
    this.enabled = false;
    this.outstanding = new Map();
    this.sequence = 0;
    this.samples = new Float32Array(512);
    this.resetBlock();
    this.port.onmessage = ({data}) => {
      if (data.type === "state" && Number.isInteger(data.generation) &&
          data.generation > this.generation) {
        this.generation = data.generation;
        this.enabled = data.enabled === true;
        this.samples.fill(0);
        this.dropped = 0;
        this.previous = null;
        this.nextFrame = null;
        this.resetBlock();
      } else if (data.type === "ack" && this.outstanding.get(data.sequence) === data.generation) {
        this.outstanding.delete(data.sequence);
      }
    };
  }
  resetBlock() {
    this.used = 0;
    this.startFrame = 0;
    this.boundaryN = this.boundarySq = this.interiorN = this.interiorSq = 0;
    this.quantum = 0;
  }
  process(inputs, outputs) {
    for (const channels of outputs) for (const channel of channels) channel.fill(0);
    if (!this.enabled) return true;
    const input = inputs[0]?.[0];
    if (!input?.length) {
      this.dropped += this.used;
      this.resetBlock();
      this.previous = this.nextFrame = null;
      return true;
    }
    if (this.nextFrame !== null && currentFrame !== this.nextFrame) {
      this.dropped += this.used;
      this.resetBlock();
      this.previous = null;
    }
    this.nextFrame = currentFrame + input.length;
    for (let i = 0; i < input.length; i++) {
      const sample = Number.isFinite(input[i]) ? input[i] : 0;
      if (this.used === 0) this.startFrame = currentFrame + i;
      this.quantum = Math.max(this.quantum, input.length);
      if (this.previous !== null) {
        const delta = sample - this.previous;
        if (i === 0) { this.boundaryN++; this.boundarySq += delta * delta; }
        else if (i % 8 === 1) { this.interiorN++; this.interiorSq += delta * delta; }
      }
      this.previous = sample;
      this.samples[this.used++] = sample;
      if (this.used !== this.samples.length) continue;
      // 6 x 32 ms blocks at the PanelPRO's matched 16 kHz rate cover
      // observed ~130 ms main-thread stalls plus boundary/ACK jitter.
      // The viewer still rejects audio older than 180 ms.
      if (this.outstanding.size < 6) {
        const samples = this.samples;
        this.samples = new Float32Array(512);
        const sequence = ++this.sequence;
        this.outstanding.set(sequence, this.generation);
        this.port.postMessage({type: "block", generation: this.generation, sequence,
          startFrame: this.startFrame, samples, quantum: this.quantum,
          dropped: this.dropped, boundaryN: this.boundaryN, boundarySq: this.boundarySq,
          interiorN: this.interiorN, interiorSq: this.interiorSq}, [samples.buffer]);
        this.dropped = 0;
      } else {
        this.dropped += this.used;
      }
      this.resetBlock();
    }
    return true;
  }
}
registerProcessor("comelit-panel-mic", ComelitPanelMicProcessor);
