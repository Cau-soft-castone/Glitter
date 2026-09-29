"""PipelineRecorder CSV와 자막 JSONL을 DisplayState로 재구성하는 보조 함수."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from collections.abc import Sequence
from typing import Any


def _validate_colors(colors: Sequence[str]) -> None:
    if isinstance(colors, (str, bytes)) or not isinstance(colors, Sequence) or not colors:
        raise ValueError('preview 색상 팔레트는 비어 있지 않은 시퀀스여야 합니다.')


def color_for_position(x: float, frame_width: int, colors: Sequence[str]) -> str:
    """화면 위치를 호출자가 전달한 좌석 색상 팔레트에 매핑한다."""
    _validate_colors(colors)
    if frame_width <= 0:
        return colors[0]
    index = min(len(colors) - 1, max(0, int(x * len(colors) / frame_width)))
    return colors[index]


def load_faces_by_frame(
    csv_path: Path | str,
    frame_width: int,
    colors: Sequence[str],
) -> dict[int, list[dict[str, Any]]]:
    """현행 PipelineRecorder 14열 CSV의 모든 얼굴 행을 프레임별로 읽는다."""
    _validate_colors(colors)
    faces: dict[int, list[dict[str, Any]]] = defaultdict(list)
    with Path(csv_path).open(newline='', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            try:
                frame_index = int(row['frame_idx'])
                track_id = int(row['track_id'])
                x = float(row['bbox_x'])
                y = float(row['bbox_y'])
                width = float(row['bbox_w'])
                height = float(row['bbox_h'])
            except (KeyError, TypeError, ValueError):
                continue
            faces[frame_index].append({
                'track_id': track_id,
                'bbox': (x, y, width, height),
                'color': color_for_position(x + width / 2, frame_width, colors),
                'active': row.get('is_speaking') == '1',
            })
    return dict(faces)


def load_caption_events(path: Path | str) -> list[dict[str, Any]]:
    """CaptionEvent JSONL을 읽고 시간순으로 정렬한다."""
    events: list[dict[str, Any]] = []
    with Path(path).open(encoding='utf-8') as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                start = float(raw['t_start'])
                end = float(raw['t_end'])
                text = str(raw['text']).strip()
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f'잘못된 CaptionEvent: {path}:{line_number}') from exc
            if start < 0 or end < start or not text:
                raise ValueError(f'잘못된 CaptionEvent: {path}:{line_number}')
            events.append({'t_start': start, 't_end': end, 'text': text})
    return sorted(events, key=lambda event: (event['t_end'], event['t_start']))


class SpeakerTimeline:
    """14열 CSV의 활성 화자 샘플로 자막 구간의 대표 색상을 찾는다."""

    def __init__(self, samples: dict[float, set[str]]) -> None:
        self.samples = samples

    @classmethod
    def from_csv(
        cls,
        path: Path | str,
        frame_width: int,
        colors: Sequence[str],
    ) -> 'SpeakerTimeline':
        _validate_colors(colors)
        samples: dict[float, set[str]] = {}
        with Path(path).open(newline='', encoding='utf-8') as stream:
            for row in csv.DictReader(stream):
                if row.get('is_speaking') != '1':
                    continue
                try:
                    timestamp = float(row['timestamp'])
                    center_x = float(row['bbox_x']) + float(row['bbox_w']) / 2
                except (KeyError, TypeError, ValueError):
                    continue
                samples.setdefault(timestamp, set()).add(color_for_position(center_x, frame_width, colors))
        return cls(samples)

    def color_for(self, event: dict[str, Any], min_coverage: float = 0.6) -> str | None:
        relevant = [
            colors for timestamp, colors in self.samples.items()
            if event['t_start'] <= timestamp <= event['t_end']
        ]
        if not relevant or any(len(colors) > 1 for colors in relevant):
            return None
        counts: dict[str, int] = {}
        for colors in relevant:
            for color in colors:
                counts[color] = counts.get(color, 0) + 1
        if not counts:
            return None
        color, count = max(counts.items(), key=lambda item: item[1])
        return color if count / len(relevant) >= min_coverage else None


def assign_caption_colors(
    events: list[dict[str, Any]],
    speakers: SpeakerTimeline,
    *,
    min_coverage: float = 0.6,
) -> list[dict[str, Any]]:
    """CaptionEvent를 복사하고 녹화된 활성 화자 색상을 연결한다."""
    return [
        {**event, 'color': speakers.color_for(event, min_coverage=min_coverage)}
        for event in events
    ]


def captions_at(
    events: list[dict[str, Any]],
    timestamp: float,
    *,
    caption_seconds: float = 5.0,
    max_captions: int = 3,
) -> list[dict[str, Any]]:
    """파이프라인의 자막 유지 시간 규칙에 맞춰 표시 목록을 만든다."""
    visible = [
        event for event in events
        if event['t_end'] <= timestamp <= event['t_end'] + caption_seconds
    ]
    return [
        {'text': event['text'], 'color': event.get('color')}
        for event in visible[-max_captions:]
    ]


def state_at(
    faces: list[dict[str, Any]],
    timestamp: float,
    captions: list[dict[str, Any]] | None = None,
    *,
    caption_seconds: float = 5.0,
    max_captions: int = 3,
) -> dict[str, Any]:
    """CSV 한 프레임을 공통 렌더러가 받는 최소 DisplayState로 변환한다."""
    active = [
        {
            'track_id': int(face['track_id']),
            'bbox': face['bbox'],
            'color': face['color'],
        }
        for face in faces if face.get('active')
    ]
    shown = captions_at(captions or [], timestamp, caption_seconds=caption_seconds, max_captions=max_captions)
    return {'active': active, 'captions': shown}
