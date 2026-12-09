"""공개 SpeakerEvent와 시간 정렬 PCM만 받는 세션 성문 코어.

임계값은 실험값이다. min_confirmations=2는 초기 후보 + 후속 독립 발화
2회를 뜻한다. 반복된 잘못된 ASD 귀속은 이 확인도 통과할 수 있다.
ASD 단독 근거는 실제 비중첩이나 사람의 신원을 입증하지 않는다.
"""
from collections import Counter, deque
from dataclasses import asdict, dataclass, fields
import math
from threading import RLock

import numpy as np

SAMPLE_RATE = 16000


@dataclass(frozen=True)
class VoiceprintConfig:
    min_segment_s: float = 1.5
    max_segment_s: float = 6.0
    min_confirmations: int = 2
    min_total_s: float = 4.5
    min_evidence_coverage: float = .90
    max_evidence_gap_s: float = .12
    min_asd_score: float = .5
    min_asd_margin: float = .5
    active_score: float = 0.0
    min_face_iou: float = .3
    cosine_threshold: float = .75
    single_candidate_threshold: float = .82
    min_margin: float = .10
    new_candidate_max_similarity: float = .45
    independent_gap_s: float = .2
    ring_seconds: float = 30.0
    max_events: int = 12000
    max_profiles: int = 16
    queue_size: int = 2
    result_queue_size: int = 64
    job_ttl_s: float = 3.0
    allow_asd_only: bool = False
    min_rms: float = .003
    max_clipped_fraction: float = .01
    clip_level: float = .999

    def __post_init__(self):
        counts = ('min_confirmations', 'max_events', 'max_profiles',
                  'queue_size', 'result_queue_size')
        for name in counts:
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(name)
        if self.min_confirmations < 2 or type(self.allow_asd_only) is not bool:
            raise ValueError('min_confirmations/allow_asd_only')
        for field in fields(self):
            if field.name not in (*counts, 'allow_asd_only'):
                value = getattr(self, field.name)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError(field.name)
        for name in ('min_segment_s', 'max_segment_s', 'ring_seconds', 'job_ttl_s', 'min_total_s'):
            if getattr(self, name) <= 0:
                raise ValueError(name)
        for name in ('min_evidence_coverage', 'min_face_iou', 'min_rms',
                     'max_clipped_fraction', 'clip_level'):
            if not 0 <= getattr(self, name) <= 1:
                raise ValueError(name)
        if self.min_evidence_coverage <= 0 or self.clip_level <= 0:
            raise ValueError('coverage/clip_level')
        for name in ('cosine_threshold', 'single_candidate_threshold', 'new_candidate_max_similarity'):
            if not -1 <= getattr(self, name) <= 1:
                raise ValueError(name)
        if not 0 <= self.min_margin <= 2 or self.min_asd_margin < 0:
            raise ValueError('margin')
        if self.independent_gap_s < 0 or self.max_evidence_gap_s < 0:
            raise ValueError('gap')
        if not self.min_segment_s <= self.max_segment_s <= self.ring_seconds:
            raise ValueError('segment/ring_seconds')
        if self.min_asd_score <= self.active_score:
            raise ValueError('min_asd_score must exceed active_score')
        if not self.new_candidate_max_similarity < self.cosine_threshold <= self.single_candidate_threshold:
            raise ValueError('similarity thresholds')

    @classmethod
    def from_mapping(cls, settings):
        # runner의 모델 경로 등 별도 키는 무시한다. 이 코어의 설정만 전달한다.
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in settings.items() if k in names})


@dataclass(frozen=True)
class VoiceprintResult:
    status: str
    candidate_id: str | None = None
    confirmed_id: str | None = None
    raw_track: int | None = None
    t_start: float | None = None
    t_end: float | None = None
    reason: str = ''
    top1: float | None = None
    margin: float | None = None
    compute_ms: float = 0.0

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class ExtractionJob:
    pcm: np.ndarray
    t_start: float
    t_end: float
    raw_track: int
    visible_tracks: frozenset[int]
    generation: int
    overlap_free: bool | None
    owner: object


def pcm_array(pcm):
    """16 kHz mono int16 외의 형태를 묵시적으로 변환하지 않는다."""
    if isinstance(pcm, bytes):
        if len(pcm) % 2:
            raise ValueError('invalid_pcm')
        return np.frombuffer(pcm, dtype='<i2')
    if not isinstance(pcm, np.ndarray) or pcm.ndim != 1 or pcm.dtype != np.dtype('int16'):
        raise ValueError('invalid_pcm')
    return pcm


def normalized_vector(value):
    vector = np.asarray(value, dtype=np.float64)
    if vector.ndim != 1 or not 1 <= vector.size <= 4096 or not np.isfinite(vector).all():
        raise ValueError('invalid_embedding')
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise ValueError('invalid_embedding')
    return vector / norm


def _time(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError('invalid_time')
    return float(value)


class PCMTimeRing:
    """샘플별 절대 인덱스로 gap/덮어쓰기를 구분하는 고정 크기 링."""
    def __init__(self, seconds):
        self.capacity = int(seconds * SAMPLE_RATE)
        self.samples = np.zeros(self.capacity, dtype=np.int16)
        self.stamps = np.full(self.capacity, -1, dtype=np.int64)
        self.end = 0

    def push(self, pcm, t_start):
        data = pcm_array(pcm)
        start = round(_time(t_start) * SAMPLE_RATE)
        if not data.size or start < self.end:
            raise ValueError('audio_out_of_order' if start < self.end else 'invalid_pcm')
        end = start + data.size
        left = max(start, end - self.capacity)
        indices = np.arange(left, end, dtype=np.int64)
        slots = indices % self.capacity
        self.samples[slots] = data[left-start:]
        self.stamps[slots] = indices
        self.end = end

    def read(self, start, end):
        left, right = round(start*SAMPLE_RATE), round(end*SAMPLE_RATE)
        if right > self.end:
            raise ValueError('audio_pending')
        if left < max(0, self.end-self.capacity):
            raise ValueError('buffer_expired')
        indices = np.arange(left, right, dtype=np.int64)
        slots = indices % self.capacity
        if not np.array_equal(self.stamps[slots], indices):
            raise ValueError('audio_gap')
        return self.samples[slots].copy()


@dataclass(frozen=True)
class _Event:
    start: float
    end: float
    track: int
    score: float
    bbox: tuple


@dataclass
class _Profile:
    id: str
    vector: np.ndarray
    anchor: np.ndarray
    first_track: int
    last_track: int
    last_end: float
    total_s: float
    confirmations: int = 0
    confirmed: bool = False


def _iou(a, b):
    x = max(0., min(a[0]+a[2], b[0]+b[2])-max(a[0], b[0]))
    y = max(0., min(a[1]+a[3], b[1]+b[3])-max(a[1], b[1]))
    intersection = x*y
    return intersection / (a[2]*a[3]+b[2]*b[3]-intersection)


class VoiceprintCore:
    """오디오/ASD 입력과 prepare/complete는 내부 잠금으로 시간 이력을 보호한다.

push_events는 해당 평가 batch의 모든 track을 한꺼번에 받아야 한다.
event bbox를 사용하며 현재 last_faces나 DeepTalk 내부 형식을 받지 않는다.
prepare의 now는 입력 세션 시각이고 worker TTL은 단조 벽시계이다.
"""
    def __init__(self, config=None):
        self.config = config or VoiceprintConfig()
        self._lock = RLock()
        self._owner = object()
        self._generation = 0
        self._counts = Counter()
        self._initialize()

    def _initialize(self):
        self._ring = PCMTimeRing(self.config.ring_seconds)
        self._events = deque(maxlen=self.config.max_events)
        self._profiles = []
        self._observed = 0.
        self._invalid_span = None
        self._evidence_floor = 0.
        self._last_end = -1.
        self._next_id = 1

    @property
    def counters(self):
        with self._lock:
            return dict(self._counts)

    @property
    def profiles(self):
        with self._lock:
            return tuple(dict(id=p.id, confirmed=p.confirmed, raw_track=p.last_track,
                              confirmations=p.confirmations, total_s=p.total_s) for p in self._profiles)

    def reset(self):
        with self._lock:
            self._generation += 1
            self._initialize()
            self._counts.clear()

    def push_audio(self, pcm, t_start):
        with self._lock:
            try:
                self._ring.push(pcm, t_start)
            except (ValueError, TypeError, OverflowError):
                self._counts['audio_rejected'] += 1
                return False
            self._counts['audio_chunks'] += 1
            return True

    def push_events(self, events, *, observed_at):
        with self._lock:
            parsed = []
            try:
                observed = _time(observed_at)
                if observed < self._observed:
                    raise ValueError('out_of_order')
                # 상한을 넘는 batch는 일부만 채택하지 않는다.
                for event in events:
                    if len(parsed) >= self.config.max_events:
                        raise ValueError('batch_overflow')
                    start, end = _time(event['t_start']), _time(event['t_end'])
                    score = float(event['score'])
                    bbox = tuple(float(v) for v in event['bbox'])
                    track = event['track_id']
                    if (end <= start or end > observed+1e-7 or not math.isfinite(score)
                            or type(track) is not int or track < 0 or len(bbox) != 4
                            or not all(math.isfinite(v) for v in bbox)
                            or bbox[2] <= 0 or bbox[3] <= 0
                            or not math.isfinite(bbox[2]*bbox[3])):
                        raise ValueError('invalid_evidence')
                    parsed.append(_Event(start, end, track, score, bbox))
            except (ValueError, TypeError, KeyError, OverflowError):
                # 깨진 경쟁 track을 버리고 나머지만 등록하는 오류를 막는다.
                end = max(self._observed, self._ring.end/SAMPLE_RATE)
                if isinstance(observed_at, (int, float)) and math.isfinite(observed_at):
                    end = max(end, observed_at)
                start = max(0., end-self.config.ring_seconds)
                if self._invalid_span:
                    start = min(start, self._invalid_span[0])
                self._invalid_span = (start, end)
                self._counts['invalid_evidence'] += 1
                return False
            self._observed = observed
            cutoff = observed-self.config.ring_seconds
            retained = [e for e in self._events if e.end > cutoff]
            retained.extend(e for e in parsed if e.end > cutoff)
            overflow = len(retained)-self.config.max_events
            if overflow > 0:
                # 경쟁 얼굴의 일부만 남은 과거 구간은 단독 발화로 재해석하지 않는다.
                self._evidence_floor = max(self._evidence_floor,
                                           max(e.end for e in retained[:overflow]))
                self._counts['evidence_evicted'] += overflow
            self._events = deque(retained[-self.config.max_events:], maxlen=self.config.max_events)
            self._counts['event_batches'] += 1
            return True

    def _result(self, status, reason, start=None, end=None, track=None, **kwargs):
        self._counts[reason] += 1
        self._counts['status_'+status] += 1
        return VoiceprintResult(status, raw_track=track, t_start=start, t_end=end,
                                reason=reason, **kwargs)

    def _evidence(self, start, end):
        if start < self._evidence_floor-1e-7:
            raise ValueError('evidence_capacity')
        if self._invalid_span and min(end, self._invalid_span[1]) > max(start, self._invalid_span[0]):
            raise ValueError('invalid_evidence')
        events = [e for e in self._events if min(end, e.end) > max(start, e.start)]
        if not events:
            raise ValueError('evidence_pending' if end > self._observed else 'no_evidence')
        # 겹친 interval을 잘라 모든 얼굴의 경쟁을 같은 시점에 평가한다.
        boundaries = sorted({start, end, *(max(start, e.start) for e in events),
                             *(min(end, e.end) for e in events)})
        starts = sorted(events, key=lambda e: e.start)
        active, cursor = [], 0
        winner, previous_box = None, None
        visible = set()
        covered, gap, max_gap = 0., 0., 0.
        for left, right in zip(boundaries, boundaries[1:]):
            if right-left <= 1e-9:
                continue
            active = [e for e in active if e.end > left+1e-9]
            while cursor < len(starts) and starts[cursor].start <= left+1e-9:
                if starts[cursor].end > left+1e-9:
                    active.append(starts[cursor])
                cursor += 1
            tracks = {}
            for event in active:
                prior = tracks.get(event.track)
                if prior and (prior.score != event.score or prior.bbox != event.bbox):
                    raise ValueError('invalid_evidence')
                tracks[event.track] = event
            visible.update(tracks)
            if not tracks:
                gap += right-left
                max_gap = max(max_gap, gap)
                continue
            gap = 0.
            ordered = sorted(tracks.values(), key=lambda e: e.score, reverse=True)
            if sum(e.score > self.config.active_score for e in ordered) > 1:
                raise ValueError('multiple_active')
            best = ordered[0]
            if best.score < self.config.min_asd_score:
                raise ValueError('low_asd_score')
            if len(ordered) > 1 and best.score-ordered[1].score < self.config.min_asd_margin:
                raise ValueError('low_asd_margin')
            if winner is not None and best.track != winner:
                raise ValueError('mixed_tracks')
            if previous_box is not None and _iou(previous_box, best.bbox) < self.config.min_face_iou:
                raise ValueError('unstable_face')
            winner, previous_box = best.track, best.bbox
            covered += right-left
        if max_gap > self.config.max_evidence_gap_s+1e-7:
            raise ValueError('evidence_gap')
        if covered/(end-start)+1e-7 < self.config.min_evidence_coverage:
            raise ValueError('evidence_coverage')
        if winner is None:
            raise ValueError('no_evidence')
        return winner, frozenset(visible)

    def prepare(self, t_start, t_end, *, now, overlap_free=None):
        with self._lock:
            track = None
            try:
                start, end, current = _time(t_start), _time(t_end), _time(now)
                if end <= start:
                    raise ValueError('invalid_time')
                if end > current+1e-7:
                    raise ValueError('audio_pending')
                length = end-start
                if length+1e-7 < self.config.min_segment_s:
                    raise ValueError('short')
                if length > self.config.max_segment_s+1e-7:
                    raise ValueError('too_long')
                if start < self._last_end-1e-7:
                    raise ValueError('noncausal_segment')
                if overlap_free is not None and type(overlap_free) is not bool:
                    raise ValueError('invalid_evidence')
                pcm = self._ring.read(start, end)
                track, visible = self._evidence(start, end)
                if overlap_free is False:
                    raise ValueError('mixed_audio')
                if overlap_free is None and not self.config.allow_asd_only:
                    raise ValueError('overlap_unverified')
                samples = pcm.astype(np.float64)/32768.
                if np.sqrt(np.mean(samples*samples)) < self.config.min_rms:
                    raise ValueError('low_rms')
                if np.mean(np.abs(samples) >= self.config.clip_level) > self.config.max_clipped_fraction:
                    raise ValueError('clipped_audio')
                pcm.flags.writeable = False
                self._counts['prepared'] += 1
                return ExtractionJob(pcm, start, end, track, visible, self._generation,
                                     overlap_free, self._owner)
            except (ValueError, TypeError, OverflowError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else 'invalid_numeric'
                status = 'pending' if reason in ('audio_pending', 'evidence_pending') else 'abstain'
                safe_start = float(t_start) if isinstance(t_start, (int, float)) and math.isfinite(t_start) else None
                safe_end = float(t_end) if isinstance(t_end, (int, float)) and math.isfinite(t_end) else None
                return self._result(status, reason, safe_start, safe_end, track)

    def complete(self, job, embedding, *, compute_ms=0.):
        """worker 전용 판정. 확인된 프로필 벡터는 어떤 후속 판정으로도 갱신하지 않는다."""
        with self._lock:
            def result(status, reason, **kwargs):
                return self._result(status, reason, job.t_start, job.t_end, job.raw_track,
                                    compute_ms=compute_ms, **kwargs)
            if job.owner is not self._owner or job.generation != self._generation:
                return result('abstain', 'session_reset')
            if job.t_start < self._last_end-1e-7:
                return result('abstain', 'noncausal_segment')
            try:
                if not math.isfinite(compute_ms) or compute_ms < 0:
                    compute_ms = 0.
                    raise ValueError('invalid_numeric')
                vector = normalized_vector(embedding)
                if self._profiles and vector.shape != self._profiles[0].vector.shape:
                    raise ValueError('embedding_dimension')
                # 준비 뒤 도착한 모순된 과거 근거도 등록 전에 다시 확인한다.
                track, visible = self._evidence(job.t_start, job.t_end)
                if track != job.raw_track:
                    raise ValueError('evidence_changed')
            except (ValueError, TypeError, OverflowError) as exc:
                return result('abstain', str(exc) if isinstance(exc, ValueError) else 'invalid_embedding')
            self._last_end = job.t_end
            scores = sorted(((float(np.clip(np.dot(p.vector, vector), -1., 1.)), p)
                             for p in self._profiles), key=lambda pair: pair[0], reverse=True)
            top1 = scores[0][0] if scores else None
            margin = top1-scores[1][0] if len(scores) > 1 else None
            metrics = dict(top1=top1, margin=margin)
            threshold = self.config.single_candidate_threshold if len(scores) == 1 else self.config.cosine_threshold
            suffix = 'asd_only_overlap_unverified' if job.overlap_free is None else 'trusted_evidence'
            if scores and top1 >= threshold:
                if margin is not None and margin < self.config.min_margin:
                    return result('abstain', 'ambiguous_margin', **metrics)
                profile = scores[0][1]
                # 같은 시각에 기존 얼굴과 새 얼굴이 보이면 재등장으로 병합하지 않는다.
                if any(t != job.raw_track and t in visible for t in (profile.first_track, profile.last_track)):
                    return result('abstain', 'visible_identity_conflict', **metrics)
                if job.t_start < profile.last_end+self.config.independent_gap_s-1e-7:
                    return result('abstain', 'not_independent', **metrics)
                if profile.confirmed:
                    profile.last_track = job.raw_track
                    profile.last_end = job.t_end
                    return result('confirmed', suffix, confirmed_id=profile.id, **metrics)
                if float(np.dot(profile.anchor, vector)) < threshold:
                    return result('abstain', 'anchor_mismatch', **metrics)
                count = profile.confirmations+1
                updated = normalized_vector(profile.vector*count+vector)
                profile.vector = updated
                profile.confirmations += 1
                profile.total_s += job.t_end-job.t_start
                profile.last_end = job.t_end
                profile.last_track = job.raw_track
                profile.confirmed = (profile.confirmations >= self.config.min_confirmations
                                     and profile.total_s+1e-7 >= self.config.min_total_s)
                if profile.confirmed:
                    return result('confirmed', suffix, confirmed_id=profile.id, **metrics)
                return result('candidate', suffix, candidate_id=profile.id, **metrics)
            if scores and top1 > self.config.new_candidate_max_similarity:
                return result('abstain', 'low_similarity', **metrics)
            if any(job.raw_track in (p.first_track, p.last_track) for p in self._profiles):
                return result('abstain', 'track_voice_conflict', **metrics)
            if len(self._profiles) >= self.config.max_profiles:
                return result('abstain', 'profile_capacity', **metrics)
            identity = f'speaker-{self._next_id}'
            self._next_id += 1
            self._profiles.append(_Profile(identity, vector.copy(), vector.copy(), job.raw_track,
                                           job.raw_track, job.t_end, job.t_end-job.t_start))
            return result('candidate', suffix, candidate_id=identity, **metrics)
