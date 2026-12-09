"""화자별 연속 프레임 판정으로 UI에 전달할 점등 상태를 유지한다."""
import math
from dataclasses import dataclass


@dataclass
class TrackState:
    end: float
    bbox: tuple
    active: bool = False
    high: int = 0
    low: int = 0
    score: float = -math.inf   # 마지막 프레임 점수(로짓). max_active 상한에서 상위 트랙을 고를 때 쓴다


class SpeakerStabilizer:
    def __init__(self, settings):
        self.settings = dict(settings)
        for key in ('on_frames', 'off_frames'):
            value = self.settings[key]
            if type(value) is not int or value <= 0:
                raise ValueError(f'display.{key}는 양의 정수여야 합니다.')
        for key in ('on_threshold', 'off_threshold', 'max_gap_seconds', 'stale_seconds'):
            value = self.settings[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f'display.{key}는 유한한 숫자여야 합니다.')
        # ASD 점수는 확률이 아닌 로짓이므로 0~1로 제한하지 않는다.
        if self.settings['off_threshold'] > self.settings['on_threshold']:
            raise ValueError('off_threshold는 on_threshold 이하여야 합니다.')
        if not 0 < self.settings['max_gap_seconds'] <= self.settings['stale_seconds']:
            raise ValueError('0 < max_gap_seconds <= stale_seconds여야 합니다.')
        # 동시 점등 상한 (11/20 팀 결정: 2). 없거나 0 이면 제한 없음. 상한을 넘는 트랙은 점수 순으로 테두리에서만 빠지고
        # 점등 상태·색은 그대로 두어 다시 올라올 때 깜빡이거나 색이 바뀌지 않게 한다.
        max_active = self.settings.get('max_active')
        if max_active is not None and (type(max_active) is not int or max_active < 0):
            raise ValueError('display.max_active는 0 이상의 정수여야 합니다(0 = 제한 없음).')
        self.max_active = max_active or 0
        self._tracks = {}

    def push(self, event, now):
        start, end = event['t_start'], event['t_end']
        if end <= start or now - end >= self.settings['stale_seconds']:
            return
        box = event['bbox']
        if len(box) != 4 or not all(math.isfinite(v) for v in box) or box[2] <= 0 or box[3] <= 0:
            return
        track = event['track_id']
        state = self._tracks.get(track)
        # 중복·역순·겹치는 구간은 연속 판정으로 세지 않는다.
        if state and (end <= state.end or start < state.end - 1e-6):
            return
        if state is None or start - state.end > self.settings['max_gap_seconds']:
            state = self._tracks[track] = TrackState(end, tuple(box))
        state.end, state.bbox = end, tuple(box)
        score = event['score']
        state.score = score
        if score >= self.settings['on_threshold']:
            state.high += 1
            state.low = 0
            if state.high >= self.settings['on_frames']:
                state.active = True
        elif score < self.settings['off_threshold']:
            state.low += 1
            state.high = 0
            if state.low >= self.settings['off_frames']:
                state.active = False
        else:
            # 중간 점수에서는 점등 상태만 유지하고 연속 횟수는 초기화한다.
            state.high = state.low = 0

    def snapshot(self, now, color_for):
        self._tracks = {track: state for track, state in self._tracks.items()
                        if now - state.end < self.settings['stale_seconds']}
        lit = [(track, state) for track, state in sorted(self._tracks.items())
               if state.active and state.end <= now]
        if self.max_active and len(lit) > self.max_active:
            # 점수 높은 순, 같으면 track_id 작은 순. 색은 상한 안에 든 트랙에만 배정한다(팔레트 소모 방지).
            lit = sorted(lit, key=lambda item: (-item[1].score, item[0]))[:self.max_active]
            lit.sort(key=lambda item: item[0])
        return [{'track_id': track, 'bbox': state.bbox, 'color': color_for(track)}
                for track, state in lit
                if color_for(track) is not None]
