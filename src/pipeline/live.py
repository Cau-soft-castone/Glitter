"""공유 PCM 분배와 단일 ASD 작업자. 장치/DeepTalk 객체는 실행부에서 주입한다."""
import queue
import threading


class AudioFanout:
    """동일 PCM을 ASD와 STT에 보내며 샘플 수로 정확한 음성 시간을 계산한다."""
    def __init__(self, inbox, stt=None):
        self.inbox, self.stt = inbox, stt
        self.samples = 0
        self.stt_error = None
        self._lock = threading.Lock()

    def disable_stt(self, reason):
        with self._lock:
            self.stt_error = str(reason)
            self.stt = None

    def feed(self, pcm):
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
            raise ValueError('비어 있지 않은 int16 PCM bytes가 필요합니다.')
        timestamp = self.samples / 16000
        try:
            self.inbox.put_nowait(('audio', timestamp, pcm))
        except queue.Full as exc:
            raise RuntimeError('ASD 입력 버퍼가 찼습니다. 음성을 버리지 않고 실행을 중단합니다.') from exc
        with self._lock:
            if self.stt is not None:
                try:
                    self.stt.feed(pcm)
                except Exception as exc:
                    self.stt_error, self.stt = str(exc), None
        self.samples += len(pcm)//2
        return timestamp


class ASDWorker(threading.Thread):
    def __init__(self, adapter, inbox, outbox):
        super().__init__(name='pipeline-asd', daemon=True)
        self.adapter, self.inbox, self.outbox = adapter, inbox, outbox
        self.error = None
        self.processed = {'audio': 0, 'video': 0}
        self.stop_requested = threading.Event()

    def emit(self, events):
        for event in events:
            try:
                self.outbox.put_nowait(event)
            except queue.Full as exc:
                raise RuntimeError('화자 이벤트 버퍼가 찼습니다.') from exc

    def run(self):
        try:
            while not self.stop_requested.is_set():
                try:
                    item = self.inbox.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    self.emit(self.adapter.finish())
                    return
                kind, timestamp, payload = item
                self.emit(getattr(self.adapter, kind)(payload, timestamp))
                self.processed[kind] += 1
        except Exception as exc:
            self.error = str(exc)
