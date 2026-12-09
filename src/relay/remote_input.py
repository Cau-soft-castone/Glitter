"""판정 입력을 비장애인 참가자 기기에서 받기 (2026-11-10, 모임 1 결정 "역할에 맞게 카메라·마이크를 받자").

기본은 맥의 카메라·마이크(토론 테이블)이고, 호스트가 "참가자 기기"를 고르면 메시지 화면(/hearing) 브라우저가
자기 카메라(JPEG, relay.input_fps)와 마이크(16kHz int16 PCM, relay.input_audio_ms 단위)를 올린다.
  POST /input/video  image/jpeg
  POST /input/audio  application/octet-stream + X-Glitter-Seq(첫 샘플 번호)
파이프라인은 영상을 카메라 대신, 소리를 마이크 대신 읽는다. 판정·STT·표시 코드는 그대로다.

시간축: 소리는 마이크 경로와 똑같이 샘플 수로 시계를 만든다(AudioFanout). 유실된 청크는 샘플 번호로 알아내
그만큼 무음을 채워 시계가 실제 시간과 같이 가게 한다. 영상은 서버 도착 시각을 쓴다.
세션 원점은 첫 소리 청크 도착(− 청크 길이)에 둔다. 그래야 샘플 시계 0 = 세션 0 이다.
"""
from __future__ import annotations
import collections
import threading
import time


class RemoteInput:
    """브라우저가 올린 최신 영상 한 장 + 소리 청크 큐. 핸들러 스레드가 넣고 파이프라인이 꺼낸다."""

    def __init__(self, audio_queue_s: float = 20.0, audio_chunk_s: float = 0.1, video_reset_s: float = 1.0):
        self._cv = threading.Condition()
        self.video_reset_s = float(video_reset_s)   # 촬영 시각이 이만큼 이상 되돌아가면 순서 역전이 아니라 새 페이지(나가기·새로고침)로 본다
        self._video: tuple[int, bytes, float] | None = None     # (seq, jpeg, 도착 perf_counter)
        self.video_seq = 0
        self._audio: collections.deque = collections.deque()    # (sample_index, pcm, 도착 perf_counter)
        self._audio_max = max(1, int(round(audio_queue_s / audio_chunk_s)))   # 0.3/0.1 = 2.999… 라 round
        self.video_received = 0
        self.audio_received = 0
        self.audio_dropped = 0            # 꺼내 가는 쪽이 없어 버린 청크 (파이프라인 시작 전 등)
        self._video_times: collections.deque = collections.deque(maxlen=120)
        self._video_captured: float | None = None   # 마지막으로 받아들인 프레임의 브라우저 촬영 시각
        self.video_stale = 0              # 더 새 프레임이 먼저 도착해 버린 프레임 (동시 전송·터널에서 생김)
        self.video_resets = 0             # 브라우저 촬영 시계가 되돌아간 횟수 (/hearing 나가기 뒤 재입장·새로고침)
        self.last_video_at: float | None = None
        self.last_audio_at: float | None = None

    # ----- 영상 -----
    def put_video(self, jpeg: bytes, captured: float | None = None) -> int:
        """captured: 브라우저 촬영 시각(초, 그쪽 시계). 동시 전송으로 먼저 찍은 것이 늦게 오면 버린다 (seq 는 그대로).

        촬영 시각은 performance.now() 라 페이지를 새로 열면 0 근처로 돌아간다. 나가기 → 재입장·새로고침 뒤
        모든 프레임이 '오래된 것'으로 버려지던 결함(12/4) — video_reset_s 이상 되돌아가면 새 시계로 받아들인다.
        순서 역전은 터널에서도 수백 ms 차이라 구분된다."""
        now = time.perf_counter()
        with self._cv:
            if captured is not None:
                if self._video_captured is not None and captured < self._video_captured:
                    if self._video_captured - captured < self.video_reset_s:
                        self.video_stale += 1
                        return self.video_seq
                    self.video_resets += 1
                self._video_captured = captured
            self.video_seq += 1
            self._video = (self.video_seq, jpeg, now)
            self.video_received += 1
            self._video_times.append(now)
            self.last_video_at = now
            self._cv.notify_all()
            return self.video_seq

    def next_video(self, after_seq: int, timeout: float = 0.5) -> tuple[int, bytes | None, float | None]:
        """after_seq 뒤의 최신 프레임 (seq, jpeg, 도착). 시간 안에 없으면 (after_seq, None, None). 밀린 프레임은 건너뛴다."""
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._video is None or self._video[0] <= after_seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return after_seq, None, None
                self._cv.wait(remaining)
            return self._video

    # ----- 소리 -----
    def put_audio(self, sample_index: int, pcm: bytes) -> None:
        now = time.perf_counter()
        with self._cv:
            self._audio.append((sample_index, pcm, now))
            self.audio_received += 1
            self.last_audio_at = now
            while len(self._audio) > self._audio_max:
                self._audio.popleft()
                self.audio_dropped += 1
            self._cv.notify_all()

    def next_audio(self, timeout: float = 0.5) -> tuple[int, bytes, float] | None:
        deadline = time.monotonic() + timeout
        with self._cv:
            while not self._audio:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)
            return self._audio.popleft()

    def wake(self) -> None:
        with self._cv:
            self._cv.notify_all()

    # ----- 상태 -----
    def video_fps(self, window_s: float = 2.0) -> float:
        now = time.perf_counter()
        with self._cv:
            n = sum(1 for t in self._video_times if now - t <= window_s)
        return n / window_s if n >= 2 else 0.0

    def stats(self) -> dict:
        now = time.perf_counter()
        return {
            'video_fps': round(self.video_fps(), 1),
            'video_received': self.video_received,
            'audio_received': self.audio_received,
            'audio_dropped': self.audio_dropped,
            'video_stale': self.video_stale,
            'video_resets': self.video_resets,
            'video_age_s': None if self.last_video_at is None else round(now - self.last_video_at, 1),
            'audio_age_s': None if self.last_audio_at is None else round(now - self.last_audio_at, 1),
        }


class RemoteAudioFeeder:
    """브라우저 PCM 을 마이크 경로와 같은 모양으로 AudioFanout 에 넣는다 (audio_chunk 샘플 단위, 샘플 시계).

    - 샘플 번호가 건너뛰면(유실) 그만큼 무음을 채운다. 시계가 실제 시간과 같이 간다.
    - 샘플 번호가 되돌아가면(브라우저 새로고침) 비어 있던 시간을 도착 시각으로 추정해 채운다.
    - 늦게 몰려온 청크(일시 정체)는 번호가 이어지므로 그대로 넣는다. 도착 시각으로 채우면 시계가 실제보다 앞서간다.
    무음 채움은 ASD 입력 큐와 STT 큐가 넘치지 않게 천천히(실시간의 약 20배) 넣는다.
    """

    def __init__(self, fanout, origin: float, chunk_samples: int, inbox=None, rate: int = 16000,
                 reset_fill_min_s: float = 0.3, fill_speed: float = 20.0):
        if chunk_samples <= 0:
            raise ValueError('chunk_samples 는 양수여야 합니다.')
        self.fanout, self.origin, self.chunk, self.inbox, self.rate = fanout, origin, int(chunk_samples), inbox, int(rate)
        self.reset_fill_min_s = float(reset_fill_min_s)
        self.fill_sleep = (self.chunk / self.rate) / float(fill_speed)
        self._expected: int | None = None
        self._pending = bytearray()
        self.filled_s = 0.0
        self.gaps = 0
        self.resets = 0
        self.chunks_fed = 0

    @property
    def clock(self) -> float:
        """다음에 들어갈 샘플의 세션 시각(초)."""
        return (self.fanout.samples + len(self._pending) // 2) / self.rate

    def feed(self, sample_index: int, pcm: bytes, arrival: float) -> None:
        """sample_index: 이 청크 첫 샘플의 브라우저 샘플 번호. arrival: perf_counter 도착 시각."""
        n = len(pcm) // 2
        if n <= 0:
            return
        if self._expected is not None:
            if sample_index > self._expected:
                self.gaps += 1
                self._fill(sample_index - self._expected)
            elif sample_index < self._expected:
                self.resets += 1
                start = (arrival - self.origin) - n / self.rate
                lag = start - self.clock
                if lag >= self.reset_fill_min_s:
                    self._fill(int(lag * self.rate))
        self._expected = sample_index + n
        self._push(pcm, paced=False)

    def _fill(self, samples: int) -> None:
        if samples <= 0:
            return
        self.filled_s += samples / self.rate
        self._push(bytes(2 * samples), paced=True)

    def _push(self, data: bytes, paced: bool) -> None:
        self._pending += data
        size = 2 * self.chunk
        while len(self._pending) >= size:
            piece = bytes(self._pending[:size])
            del self._pending[:size]
            self._wait_room()
            self.fanout.feed(piece)
            self.chunks_fed += 1
            if paced:
                time.sleep(self.fill_sleep)

    def _wait_room(self) -> None:
        if self.inbox is None or not getattr(self.inbox, 'maxsize', 0):
            return
        while self.inbox.qsize() >= self.inbox.maxsize - 8:
            time.sleep(0.01)
