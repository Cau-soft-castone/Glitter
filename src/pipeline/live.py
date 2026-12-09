"""공유 PCM 분배와 단일 ASD 작업자. 장치/DeepTalk 객체는 실행부에서 주입한다."""
import queue
import threading
import time

_NO_ITEM = object()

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

    def attach_stt(self, stt):
        """죽은 STT 자리에 새 세션을 붙인다. 지금까지 보낸 음성 길이를 자막 시각의 기준점으로 넘겨
        새 세션의 자막이 세션 시계(샘플 수 / 16000)에 그대로 이어지게 한다."""
        with self._lock:
            rebase = getattr(stt, 'rebase', None)
            if rebase is not None:
                rebase(self.samples / 16000)
            self.stt = stt
            self.stt_error = None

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


class SttSupervisor:
    """STT 가 죽으면(큐 초과·재연결 실패·네트워크) 잠시 뒤 새 세션을 만들어 fanout 에 다시 붙인다.
    자막은 끊긴 구간만 잃고 이어진다. 실패하면 간격을 두 배로 늘려(최대 max_delay) 방이 닫힐 때까지 계속 시도한다.
    12/4 데모에서 270초 연결 교체 중 STT 가 꺼진 뒤 방이 닫힐 때까지 자막이 안 나온 문제(12/9)."""
    def __init__(self, fanout, factory, client=None, *, delay=3.0, max_delay=30.0,
                 clock=time.monotonic, log=print, threaded=True):
        self.fanout, self.factory, self.client = fanout, factory, client
        self.delay, self.max_delay = float(delay), float(max_delay)
        self.clock, self.log = clock, log
        self.threaded = threaded     # 연결(최대 connect_timeout 초)을 별도 스레드에서. False 는 테스트용 동기 실행
        self.restarts = 0            # 다시 붙인 횟수
        self.failures = 0            # 다시 붙이기 시도가 실패한 횟수
        self._due = None             # 다음 시도 시각. None 이면 정상 동작 중
        self._wait = self.delay
        self._worker = None          # 연결 중인 스레드
        self._result = None          # (client, error) — 스레드가 끝나면 채움
        self._stopped = False

    def stop(self):
        """종료 때. 늦게 끝난 연결은 attach 하지 않고 버린다."""
        self._stopped = True

    def _connect(self):
        # 실행 루프(영상 표시)를 막지 않도록 다른 스레드에서 연결한다. old.abort() 의 join(2초)도 여기서.
        try:
            self._result = (self.factory(), None)
        except Exception as exc:
            self._result = (None, exc)

    def step(self):
        """실행 루프가 틱마다 부른다. 살아 있는 클라이언트(또는 None)를 돌려준다. 블로킹하지 않는다."""
        error = self.fanout.stt_error
        if error and self._due is None and self._worker is None:
            self.log(f'[STT 중단] {error} / ASD 입력은 계속됩니다. {self._wait:g}초 뒤 자막을 다시 연결합니다.')
            old, self.client = self.client, None
            if old is not None:
                if self.threaded:
                    threading.Thread(target=lambda: self._abort(old), name='stt-abort', daemon=True).start()
                else:
                    self._abort(old)
            self._due = self.clock() + self._wait
        if self._due is not None and self._worker is None and self.clock() >= self._due and not self._stopped:
            self._due = None
            self._result = None
            if self.threaded:
                self._worker = threading.Thread(target=self._connect, name='stt-reconnect', daemon=True)
                self._worker.start()
            else:
                self._connect()
                self._worker = _DONE
        if self._worker is not None and (self._worker is _DONE or not self._worker.is_alive()):
            self._worker = None
            client, exc = self._result
            self._result = None
            if exc is not None or client is None:
                self.failures += 1
                self._wait = min(self._wait * 2, self.max_delay)
                self.log(f'[STT 재연결 실패] {exc} / {self._wait:g}초 뒤 다시 시도합니다.')
                self._due = self.clock() + self._wait
            elif self._stopped:
                self._abort(client)
            else:
                self.fanout.attach_stt(client)
                self.client = client
                self.restarts += 1
                self._wait = self.delay
                self.log(f'[STT 재연결] 자막을 다시 받습니다 ({self.restarts}회째).')
        return self.client

    @staticmethod
    def _abort(client):
        try:
            client.abort()
        except Exception:
            pass


_DONE = object()


class ASDWorker(threading.Thread):
    def __init__(self, adapter, inbox, outbox):
        super().__init__(name='pipeline-asd', daemon=True)
        self.adapter, self.inbox, self.outbox = adapter, inbox, outbox
        self.error = None
        self.processed = {'audio': 0, 'video': 0}
        self.stop_requested = threading.Event()
        self.finish_requested = threading.Event()
        self._video_lock = threading.Lock()
        self._latest_video = None
        self._audio_since_video = 0

    def emit(self, events):
        for event in events:
            try:
                self.outbox.put_nowait(event)
            except queue.Full as exc:
                raise RuntimeError('화자 이벤트 버퍼가 찼습니다.') from exc

    def run(self):
        try:
            while not self.stop_requested.is_set():
                if self.finish_requested.is_set():
                    # 종료 때 오래 쌓인 영상 프레임을 모두 재생하면 실시간 실행이
                    # 수십 초 지연될 수 있다. 오디오는 이미 fanout에서 전달된
                    # 구간만 처리하고, 과거 영상 프레임은 버린 뒤 마지막 판정을 낸다.
                    for _, timestamp, payload in self._discard_video_backlog():
                        self.emit(self.adapter.audio(payload, timestamp))
                        self.processed['audio'] += 1
                    self.emit(self.adapter.finish())
                    return
                if self._audio_since_video >= 1:
                    # 영상 분석 중 쌓인 음성을 먼저 따라잡는다. 30ms 청크마다
                    # 비싼 영상 분석을 끼우면 오디오 시계가 계속 뒤처진다.
                    # 현재 큐의 스냅샷만 처리해 영상도 계속 실행되게 한다.
                    for _, timestamp, payload in self._take_pending_audio():
                        self.emit(self.adapter.audio(payload, timestamp))
                        self.processed['audio'] += 1
                    item = self._take_video()
                    if item is _NO_ITEM:
                        item = self._get_audio_or_legacy_item()
                else:
                    item = self._get_audio_or_legacy_item()
                    if item is _NO_ITEM:
                        item = self._take_video()
                if item is _NO_ITEM:
                    self.stop_requested.wait(0.01)
                    continue
                if item is None:
                    self.emit(self.adapter.finish())
                    return
                kind, timestamp, payload = item
                self.emit(getattr(self.adapter, kind)(payload, timestamp))
                self.processed[kind] += 1
                self._audio_since_video = self._audio_since_video + 1 if kind == 'audio' else 0
        except Exception as exc:
            self.error = str(exc)

    def submit_video(self, timestamp, frame):
        """실시간 입력용 최신 영상만 보관한다. 오래된 영상은 자동 대체한다."""
        with self._video_lock:
            replaced = self._latest_video is not None
            self._latest_video = ('video', timestamp, frame)
            return replaced

    def _take_video(self):
        with self._video_lock:
            item, self._latest_video = self._latest_video, None
            return _NO_ITEM if item is None else item

    def _get_audio_or_legacy_item(self):
        """오디오 큐를 읽고 기존 테스트용 video 큐 입력도 호환한다."""
        with self.inbox.mutex:
            for index, item in enumerate(self.inbox.queue):
                if item is not None and item[0] == 'audio':
                    del self.inbox.queue[index]
                    self.inbox.not_full.notify()
                    return item
            if self.inbox.queue:
                item = self.inbox.queue.popleft()
                self.inbox.not_full.notify()
                return item
        return _NO_ITEM

    def request_finish(self):
        """현재 작업 뒤 지연된 영상 입력을 버리고 빠르게 종료한다."""
        self.finish_requested.set()

    def _take_pending_audio(self):
        with self.inbox.mutex:
            audio = [item for item in self.inbox.queue
                     if item is not None and item[0] == 'audio']
            remaining = [item for item in self.inbox.queue
                         if item is None or item[0] != 'audio']
            self.inbox.queue.clear()
            self.inbox.queue.extend(remaining)
            self.inbox.not_full.notify_all()
        return audio

    def _discard_video_backlog(self):
        # Queue의 mutex 아래에서만 내부 deque를 만져 생산자와의 경쟁을 피한다.
        with self.inbox.mutex:
            kept = []
            while self.inbox.queue:
                item = self.inbox.queue.popleft()
                if item is not None and item[0] == 'audio':
                    kept.append(item)
            self.inbox.not_full.notify_all()
        with self._video_lock:
            self._latest_video = None
        return kept
