// Glitter 판정 입력 — 메시지 화면(/hearing) 브라우저의 마이크를 16kHz int16 PCM 으로 바꿔 메인 스레드로 넘긴다.
// 선형 보간 리샘플(브라우저 sampleRate → 16000). chunkMs 마다 {seq: 첫 샘플 번호, pcm: ArrayBuffer} 를 post 한다.
// 출력은 무음(스피커로 되돌리지 않는다). 그래도 destination 에 연결해 두어야 모든 브라우저가 process() 를 돌린다.
class GlitterPcm extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = (options && options.processorOptions) || {};
    this.target = o.targetRate || 16000;
    this.chunk = Math.max(1, Math.round(this.target * (o.chunkMs || 100) / 1000));
    this.ratio = sampleRate / this.target;        // 입력 샘플 / 출력 샘플
    this.buf = new Int16Array(this.chunk);
    this.fill = 0;
    this.seq = 0;
    this.pos = 1;                                   // data 기준 실수 위치. data[0] 은 이전 블록 마지막 샘플
    this.prev = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) return true;
    const block = input[0];
    const data = new Float32Array(block.length + 1);
    data[0] = this.prev;
    data.set(block, 1);
    this.prev = block[block.length - 1];
    let pos = this.pos;
    while (pos + 1 < data.length) {
      const i = Math.floor(pos), f = pos - i;
      const v = data[i] + (data[i + 1] - data[i]) * f;
      this.buf[this.fill++] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
      if (this.fill === this.chunk) {
        this.port.postMessage({seq: this.seq, pcm: this.buf.buffer.slice(0)});
        this.seq += this.chunk;
        this.fill = 0;
      }
      pos += this.ratio;
    }
    this.pos = pos - block.length;                  // 다음 블록에서는 data[1] 이 block[0] 이므로 block.length 만큼 당긴다
    return true;
  }
}
registerProcessor('glitter-pcm', GlitterPcm);
