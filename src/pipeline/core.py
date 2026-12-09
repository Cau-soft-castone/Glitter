"""입력 장치와 무관한 파이프라인 뼈대.

단일 조정 스레드에서 push_speaker / push_caption / snapshot을 호출한다.
호출자는 생산자 결과를 큐로 전달하고 단일 스레드에서 소비해야 한다. 점등 상태는 연속 ASD 프레임과 유효 시간으로 안정화한다.
"""
import math
from collections import deque
from copy import deepcopy
from pathlib import Path

import yaml

from .events import CaptionEvent, DisplayState, SpeakerEvent
from .matcher import match_speaker, overlapping_tracks
from .stabilizer import SpeakerStabilizer


def validate_interval(event):
    start, end = event['t_start'], event['t_end']
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (start, end)) or start < 0 or end < start:
        raise ValueError('이벤트 시간은 0 이상이며 t_end >= t_start여야 합니다.')


class Pipeline:
    def __init__(self, config_path=None):
        path = config_path or Path(__file__).resolve().parents[2] / 'config.yaml'
        with open(path, encoding='utf-8') as f:
            config = yaml.safe_load(f)
        self.settings = config['pipeline']
        # 화자 점수 임계는 asd 절과 공유한다 (2026-09-22 통합). 점수는 로짓이라 0~1 범위 검사를 하지 않는다.
        self.score_threshold = config['asd']['on_thr']
        if not isinstance(self.score_threshold, (int, float)) or not math.isfinite(self.score_threshold):
            raise ValueError('asd.on_thr는 유한한 숫자여야 합니다.')
        for name in ('history_seconds', 'caption_seconds', 'max_history_events', 'max_captions'):
            value = self.settings[name]
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name}는 양수여야 합니다.')
        for name in ('overlap_min_s', 'tail_min_s', 'tail_gap_s'):
            value = self.settings[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f'{name}는 0 이상의 숫자여야 합니다.')
        if not self.settings['colors']:
            raise ValueError('화자 색상이 필요합니다.')
        display_settings = dict(self.settings['display'])
        display_settings['on_threshold'] = config['asd']['on_thr']
        display_settings['off_threshold'] = config['asd']['off_thr']
        self._display = SpeakerStabilizer(display_settings)
        self._history = deque()
        self._colors = {}
        self._captions = deque(maxlen=int(self.settings['max_captions']))
        self._now = 0.0
        self._history_floor = 0.0

    def push_speaker(self, event: SpeakerEvent):
        validate_interval(event)
        if not isinstance(event['track_id'], int) or event['track_id'] < 0:
            raise ValueError('track_id는 0 이상의 정수여야 합니다.')
        if not math.isfinite(event['score']):
            raise ValueError('score는 유한한 숫자여야 합니다.')
        self._display.push(event, self._now)
        self._history.append(deepcopy(event))
        while len(self._history) > int(self.settings['max_history_events']):
            removed = self._history.popleft()
            self._history_floor = max(self._history_floor, removed['t_end'])

    def push_caption(self, event: CaptionEvent, *, received_at: float):
        validate_interval(event)
        self._advance(received_at)
        if event['t_end'] > received_at:
            raise ValueError('자막 종료 시각이 도착 시각보다 늦습니다. 시간축을 확인해 주세요.')
        if event['text'].strip():
            self._captions.append((deepcopy(event), received_at, {}))

    def _advance(self, now):
        if not math.isfinite(now) or now < self._now:
            raise ValueError('세션 시간은 역행할 수 없습니다.')
        self._now = now
        cutoff = max(0, now - self.settings['history_seconds'])
        self._history_floor = max(self._history_floor, cutoff)
        self._history = deque(e for e in self._history if e['t_end'] > cutoff)
        while self._captions and now - self._captions[0][1] >= self.settings['caption_seconds']:
            self._captions.popleft()

    def color_for(self, track_id: int) -> str | None:
        """점등된 트랙에 배정한 색. 미점등·회수된 ID는 None."""
        return self._colors.get(track_id)

    def step(self, now: float, *, speakers=(), captions=()) -> DisplayState:
        """ASD·STT 결과를 받아 UI에 전달할 상태를 만든다.

        now와 이벤트 시간은 같은 세션 시작 기준 초를 사용한다.
        조정 스레드에서 호출하며, 입력이 없어도 호출해야 표시가 만료된다.
        장치 읽기·모델 실행·API 호출·화면 그리기는 각 담당 모듈이 맡는다.
        늦게 도착한 결과는 기존 기록과 합쳐 다음 상태에 반영한다.
        """
        self._advance(now)
        for event in speakers:
            self.push_speaker(event)
        for event in captions:
            self.push_caption(event, received_at=now)
        return self.snapshot(now)

    def snapshot(self, now: float) -> DisplayState:
        self._advance(now)
        # 안정화기가 만료된 트랙을 제거하도록 먼저 갱신한다.
        self._display.snapshot(now, self.color_for)
        matched = []
        for event, _, saved in self._captions:
            track = None if event['t_start'] < self._history_floor else match_speaker(
                event, list(self._history), score_threshold=self.score_threshold,
                overlap_min_s=self.settings['overlap_min_s'],
                tail_min_s=self.settings['tail_min_s'], tail_gap_s=self.settings['tail_gap_s'])
            # 표시된 자막의 색은 트랙 만료 후에도 자막 수명 동안 예약한다.
            if saved.get('track') != track:
                saved.clear()
            if track in self._colors:
                saved.update(track=track, color=self._colors[track])
            matched.append((event, track, saved))
        reserved = {saved.get('color') for _, _, saved in matched}
        # 한 번 배정한 색은 유지한다(참가자별 고유 색, FR-06). 팔레트가 모두 쓰인 뒤에만
        # 만료된 트랙의 색을 회수해 새 트랙에 돌린다.
        if len(self._colors) >= len(self.settings['colors']):
            self._colors = {track: color for track, color in self._colors.items()
                            if track in self._display._tracks or color in reserved}

        def assign_color(track):
            if track not in self._colors:
                used = set(self._colors.values()) | reserved
                available = next((c for c in self.settings['colors'] if c not in used), None)
                if available is not None:
                    self._colors[track] = available
            return self.color_for(track)

        active = self._display.snapshot(now, assign_color)
        captions = []
        for event, track, saved in matched:
            color = saved.get('color', self._colors.get(track))
            if color is not None:
                saved.update(track=track, color=color)
            overlap_colors = []
            if track is None and event['t_start'] >= self._history_floor:
                overlaps = overlapping_tracks(
                    event, list(self._history), score_threshold=self.score_threshold,
                    overlap_min_s=self.settings['overlap_min_s'])
                # 자막 구간 내 마지막 유효 박스를 기준으로 화면 왼쪽부터 정렬한다.
                positions = {}
                for speaker in self._history:
                    candidate = speaker['track_id']
                    if (candidate in overlaps and speaker['score'] >= self.score_threshold
                            and speaker['t_start'] < event['t_end']
                            and speaker['t_end'] > event['t_start']):
                        position = (speaker['t_end'], speaker['bbox'][0])
                        if candidate not in positions or position > positions[candidate]:
                            positions[candidate] = position
                ordered = sorted(overlaps, key=lambda candidate: (positions[candidate][1], candidate))
                overlap_colors = [self._colors[candidate] for candidate in ordered
                                  if candidate in self._colors]
                if len(overlap_colors) < 2:
                    overlap_colors = []
            captions.append({'text': event['text'], 'color': color,
                             'overlap_colors': overlap_colors})
        return {'active': active, 'captions': captions}
