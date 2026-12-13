class CaptionPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frameSize = Math.round(sampleRate / 5);
    this.buffer = new Int16Array(this.frameSize);
    this.used = 0;
    this.energy = 0;
  }

  process(inputs) {
    const channels = inputs[0];
    if (!channels?.length) return true;
    for (let i = 0; i < channels[0].length; i += 1) {
      let mono = 0;
      for (const channel of channels) mono += channel[i];
      mono = Math.max(-1, Math.min(1, mono / channels.length));
      this.energy += mono * mono;
      this.buffer[this.used++] = Math.round(mono < 0 ? mono * 32768 : mono * 32767);
      if (this.used === this.buffer.length) {
        const pcm = this.buffer;
        const rms = Math.sqrt(this.energy / this.used);
        const end = (currentFrame + i + 1) / sampleRate;
        this.port.postMessage({ pcm, rms, end }, [pcm.buffer]);
        this.buffer = new Int16Array(this.frameSize);
        this.used = 0;
        this.energy = 0;
      }
    }
    return true;
  }
}

registerProcessor("caption-pcm", CaptionPCM);
