"""추론 하나만 실행하는 bounded shadow worker. UI/제품 경로에 관여하지 않는다."""
from collections import Counter, deque
from dataclasses import replace
import math
from threading import Condition, Thread
from time import monotonic, perf_counter

from .core import ExtractionJob, SAMPLE_RATE, VoiceprintResult, pcm_array


class ShadowWorker:
    """submit은 기다리지 않는다. 파일 모드는 wait_idle 후 poll로 결과를 수집한다.

모델은 생성 전에 초기화해야 한다. wait_idle은 결과 큐를 비우지 않으므로 파일
runner는 작은 batch마다 drain/poll해야 한다. reset은 진행 중 추론의 결과도 버린다.
"""
    def __init__(self, core, extractor, config=None):
        self.core = core
        self.extractor = extractor
        self.config = config or core.config
        if self.config != core.config:
            raise ValueError('worker/core config mismatch')
        self._condition = Condition()
        self._jobs = deque()
        self._results = deque(maxlen=self.config.result_queue_size)
        self._counts = Counter()
        self._busy_drops = 0
        self._generation = 0
        self._inflight = False
        self._closed = False
        self._thread = Thread(target=self._run, name='voiceprint-shadow', daemon=True)
        self._thread.start()

    @property
    def counters(self):
        with self._condition:
            return dict(self._counts, submit_busy=self._busy_drops)

    def _publish(self, result):
        if len(self._results) == self.config.result_queue_size:
            self._counts['result_dropped'] += 1
        self._results.append(result)
        self._counts[result.reason] += 1

    @staticmethod
    def _failure(job, reason, compute_ms=0.):
        return VoiceprintResult('abstain', raw_track=job.raw_track,
                                t_start=job.t_start, t_end=job.t_end,
                                reason=reason, compute_ms=compute_ms)

    def submit(self, job):
        if not isinstance(job, ExtractionJob):
            return False
        if not self._condition.acquire(blocking=False):
            self._busy_drops += 1
            return False
        try:
            reason = None
            if self._closed:
                reason = 'worker_closed'
            elif not getattr(self.extractor, 'available', False):
                reason = 'model_unavailable'
            elif len(self._jobs) >= self.config.queue_size:
                reason = 'queue_full'
            else:
                try:
                    data = pcm_array(job.pcm)
                    if not 0 < data.size <= round(self.config.max_segment_s*SAMPLE_RATE):
                        raise ValueError('invalid_pcm')
                    if data.size != round(job.t_end*SAMPLE_RATE)-round(job.t_start*SAMPLE_RATE):
                        raise ValueError('invalid_pcm')
                    copied = data.copy()
                    copied.flags.writeable = False
                except (ValueError, TypeError, OverflowError):
                    reason = 'invalid_pcm'
            if reason:
                self._publish(self._failure(job, reason))
                return False
            self._jobs.append((replace(job, pcm=copied), monotonic(), self._generation))
            self._counts['submitted'] += 1
            self._condition.notify()
            return True
        finally:
            self._condition.release()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or bool(self._jobs))
                if self._closed:
                    return
                job, submitted, generation = self._jobs.popleft()
                if monotonic()-submitted > self.config.job_ttl_s:
                    self._publish(self._failure(job, 'queue_expired'))
                    job = None
                    self._condition.notify_all()
                    continue
                self._inflight = True
            begin = perf_counter()
            vector, reason = None, None
            try:
                vector = self.extractor.extract(job.pcm)
            except Exception as exc:
                # 예외 문자열 대신 한정된 이유만 출력한다.
                reason = 'extractor_not_ready' if str(exc) == 'extractor_not_ready' else 'model_error'
            elapsed = (perf_counter()-begin)*1000.
            with self._condition:
                try:
                    if generation != self._generation or self._closed:
                        self._counts['discarded_after_reset_or_close'] += 1
                    elif monotonic()-submitted > self.config.job_ttl_s:
                        self._publish(self._failure(job, 'inference_expired', elapsed))
                    elif reason:
                        self._publish(self._failure(job, reason, elapsed))
                    else:
                        try:
                            result = self.core.complete(job, vector, compute_ms=elapsed)
                        except Exception:
                            result = self._failure(job, 'core_error', elapsed)
                        self._publish(result)
                    self._counts['inferences'] += 1
                    self._counts['compute_ms_total'] += elapsed
                    self._counts['queue_wait_ms_total'] += max(0., (begin-submitted)*1000.)
                finally:
                    self._inflight = False
                    job, vector = None, None
                    self._condition.notify_all()

    def poll(self):
        with self._condition:
            result = list(self._results)
            self._results.clear()
            return result

    def wait_idle(self, timeout=None):
        """대기 큐와 실행 중 추론이 모두 비면 True. timeout은 벽시계 초이다."""
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError('invalid_timeout')
        with self._condition:
            return self._condition.wait_for(lambda: not self._jobs and not self._inflight,
                                            timeout=timeout)

    def reset(self):
        with self._condition:
            self._generation += 1
            self._jobs.clear()
            self._results.clear()
            self._counts.clear()
            self._busy_drops = 0
            self.core.reset()
            self._condition.notify_all()

    def close(self, timeout=5.):
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError('invalid_timeout')
        with self._condition:
            self._closed = True
            self._generation += 1
            self._counts['discarded_on_close'] += len(self._jobs)
            self._jobs.clear()
            self.core.reset()
            self._condition.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive()
