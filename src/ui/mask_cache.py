"""실시간 인물 분할 빈도를 제한해 UI 프레임 속도를 안정화한다."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from .human_segmenter import split_people_by_faces


class MaskCache:
    def __init__(self, max_fps: float = 15.0) -> None:
        if not isinstance(max_fps, (int, float)) or isinstance(max_fps, bool) or max_fps <= 0:
            raise ValueError('mask_fps는 양수여야 합니다.')
        self.interval = 1.0 / float(max_fps)
        self._updated_at = -float('inf')
        self._tracks: tuple[object, ...] = ()
        self._masks = []

    def masks_for(self, frame, faces: Sequence[Mapping[str, object]], now: float, segmenter):
        tracks = tuple(face.get('track_id') for face in faces)
        if tracks != self._tracks or now - self._updated_at >= self.interval:
            person_mask = segmenter.segment(frame)
            self._masks = split_people_by_faces(person_mask, faces)
            self._tracks = tracks
            self._updated_at = now
        return self._masks

    def clear(self) -> None:
        self._updated_at = -float('inf')
        self._tracks = ()
        self._masks = []


LiveMaskCache = MaskCache
