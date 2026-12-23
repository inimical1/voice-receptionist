// AudioWorklet processor for downsampling microphone audio to mono 16kHz 16-bit PCM.

class AudioRecorderProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // 16 kHz sample rate, 20 ms chunks (16000 * 0.02 = 320 samples)
    this.targetSampleRate = 16000;
    this.chunkSize = 320;
    this.buffer = new Float32Array(this.chunkSize);
    this.bufferIndex = 0;
    this.resampleRatio = sampleRate / this.targetSampleRate;
    this.resamplePhase = 0;
  }

  process(inputs, outputs, parameters) {
    const input = inputs[0];
    if (!input || input.length === 0) {
      return true;
    }

    const channelCount = input.length;
    const inputLength = input[0].length;
    const mono = new Float32Array(inputLength);

    // Mix all available audio channels into a single mono channel
    for (let c = 0; c < channelCount; c++) {
      const channel = input[c];
      for (let i = 0; i < inputLength; i++) {
        mono[i] += channel[i] / channelCount;
      }
    }

    // Resample incoming audio frames to 16 kHz using linear interpolation
    while (this.resamplePhase < inputLength) {
      const index = Math.floor(this.resamplePhase);
      const nextIndex = Math.min(index + 1, inputLength - 1);
      const frac = this.resamplePhase - index;
      const sample = mono[index] * (1 - frac) + mono[nextIndex] * frac;

      this.buffer[this.bufferIndex++] = sample;

      // When 320 samples (20 ms) are accumulated, convert to 16-bit PCM and post
      if (this.bufferIndex >= this.chunkSize) {
        const pcm16 = new Int16Array(this.chunkSize);
        for (let j = 0; j < this.chunkSize; j++) {
          const s = Math.max(-1, Math.min(1, this.buffer[j]));
          pcm16[j] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
        this.port.postMessage(pcm16.buffer, [pcm16.buffer]);
        this.bufferIndex = 0;
      }

      this.resamplePhase += this.resampleRatio;
    }

    this.resamplePhase -= inputLength;
    return true;
  }
}

registerProcessor("audio-recorder-processor", AudioRecorderProcessor);
