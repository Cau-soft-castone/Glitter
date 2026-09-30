"""DisplayState와 얼굴 박스를 프레임 하나로 합성하는 UI 조정기."""
from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .caption_renderer import CaptionStyle, draw_caption_panels, find_font_path, load_font_data
from .human_segmenter import MODEL_FILENAME, MODEL_SHA256, MODEL_URL, ModelCache, PPHumanSegmenter
from .mask_cache import MaskCache
from .neon_renderer import NeonStyle, draw_active_speakers, draw_mask_outline


COLOR_NAMES = {
    '#3BE8B0': '초록색',
    '#55E7AC': '초록색',
    '#FFB347': '주황색',
    '#67B7FF': '파란색',
    '#6BABFF': '파란색',
    '#EF85FF': '보라색',
    '#C783FF': '보라색',
    '#FFF176': '노란색',
    '#FF7F91': '분홍색',
}


def _number(value: Any, name: str, *, minimum: float = 0.0, strict: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name}은 유한한 숫자여야 합니다.')
    if (strict and value <= minimum) or (not strict and value < minimum):
        comparator = '초과' if strict else '이상'
        raise ValueError(f'{name}은 {minimum} {comparator}이어야 합니다.')
    return float(value)


def validate_ui_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """ui 절을 검증하고 기본값을 채운 복사본을 반환한다."""
    if not isinstance(config, Mapping):
        raise ValueError('config는 매핑이어야 합니다.')
    raw = config.get('ui', {})
    if not isinstance(raw, Mapping):
        raise ValueError('config.yaml의 ui 절은 매핑이어야 합니다.')
    ui = dict(raw)
    status_caption = ui.get('status_caption', True)
    if not isinstance(status_caption, bool):
        raise ValueError('ui.status_caption은 true 또는 false여야 합니다.')
    max_people = ui.get('max_people', 6)
    if isinstance(max_people, bool) or not isinstance(max_people, int) or max_people <= 0:
        raise ValueError('ui.max_people은 양의 정수여야 합니다.')
    mask_fps = _number(ui.get('mask_fps', 15), 'ui.mask_fps', minimum=0, strict=True)
    model_cache = ui.get('model_cache', '~/.cache/glitter')
    if not isinstance(model_cache, (str, Path)) or not str(model_cache).strip():
        raise ValueError('ui.model_cache는 비어 있지 않은 경로여야 합니다.')
    model_url = ui.get('model_url', MODEL_URL)
    model_sha256 = ui.get('model_sha256', MODEL_SHA256)
    if not isinstance(model_url, str) or not model_url.startswith(('https://', 'http://')):
        raise ValueError('ui.model_url은 HTTP(S) URL이어야 합니다.')
    if not isinstance(model_sha256, str) or len(model_sha256) != 64 or any(c not in '0123456789abcdefABCDEF' for c in model_sha256):
        raise ValueError('ui.model_sha256는 SHA256 16진수 문자열이어야 합니다.')
    timeout = _number(ui.get('model_timeout', 60), 'ui.model_timeout', minimum=0, strict=True)

    neon_raw = ui.get('neon', {})
    caption_raw = ui.get('caption', {})
    if not isinstance(neon_raw, Mapping) or not isinstance(caption_raw, Mapping):
        raise ValueError('ui.neon과 ui.caption은 매핑이어야 합니다.')
    neon_defaults = {
        'outline_padding': 8, 'outline_width': 3, 'glow_sigma': 8.0,
        'glow_alpha': 0.78, 'line_alpha': 1.0,
    }
    caption_defaults = {
        'font_size': 24, 'max_width_ratio': 0.76, 'padding_x': 25,
        'padding_y': 11, 'gap': 8, 'bottom_margin': 42, 'radius': 15,
        'border_width': 3, 'glow_radius': 9, 'background_alpha': 205,
        'neutral_color': '#CDD4DE',
    }
    neon = {**neon_defaults, **dict(neon_raw)}
    caption = {**caption_defaults, **dict(caption_raw)}
    for key in ('outline_padding', 'outline_width', 'glow_sigma', 'glow_alpha', 'line_alpha'):
        _number(neon[key], f'ui.neon.{key}', minimum=0, strict=key in ('outline_padding', 'outline_width', 'glow_sigma'))
    if neon['glow_alpha'] > 1 or neon['line_alpha'] > 1:
        raise ValueError('ui.neon alpha 값은 0~1 범위여야 합니다.')
    for key in ('font_size', 'padding_x', 'padding_y', 'gap', 'bottom_margin', 'radius', 'border_width', 'glow_radius'):
        _number(caption[key], f'ui.caption.{key}', minimum=0, strict=True)
    _number(caption['max_width_ratio'], 'ui.caption.max_width_ratio', minimum=0, strict=True)
    if caption['max_width_ratio'] > 1:
        raise ValueError('ui.caption.max_width_ratio는 1 이하여야 합니다.')
    _number(caption['background_alpha'], 'ui.caption.background_alpha', minimum=0)
    if caption['background_alpha'] > 255:
        raise ValueError('ui.caption.background_alpha는 255 이하여야 합니다.')

    return {
        'status_caption': status_caption,
        'max_people': max_people,
        'mask_fps': mask_fps,
        'model_cache': str(model_cache),
        'model_url': model_url,
        'model_sha256': model_sha256,
        'model_timeout': timeout,
        'neon': neon,
        'caption': caption,
    }


def captions_for_active(active: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """자막이 없고 상태 문구를 켠 경우 사용할 일반화된 폴백 문구."""
    if not active:
        return []
    if len(active) == 1:
        color = active[0].get('color')
        if isinstance(color, str):
            color_name = COLOR_NAMES.get(color.strip().upper(), '색상')
            return [{'text': f'{color_name} 테두리 발화자가 발화 중입니다.', 'color': color}]
        return [{'text': '발화자가 발화 중입니다.', 'color': None}]
    if len(active) == 2:
        return [{'text': '두 발화자가 동시에 발화 중입니다.', 'color': None}]
    return [{'text': f'{len(active)}명의 발화자가 동시에 발화 중입니다.', 'color': None}]


class UIRenderer:
    """초기화 때만 모델·파일을 준비하고 이후에는 프레임 합성만 수행한다."""

    def __init__(self, config: Mapping[str, Any]):
        self.settings = validate_ui_config(config)
        self.neon_style = NeonStyle(**self.settings['neon'])
        self.caption_style = CaptionStyle(**self.settings['caption'])
        self.status_caption = self.settings['status_caption']
        self.max_people = self.settings['max_people']
        pipeline = config.get('pipeline', {})
        max_captions = pipeline.get('max_captions', 3) if isinstance(pipeline, Mapping) else 3
        if isinstance(max_captions, bool) or not isinstance(max_captions, int) or max_captions <= 0:
            raise ValueError('pipeline.max_captions은 양의 정수여야 합니다.')
        self.max_captions = max_captions
        self.font_path = find_font_path()
        self.font_data = load_font_data(self.font_path)
        self.mask_cache = MaskCache(self.settings['mask_fps'])
        self._last_render_at = -float('inf')
        self._track_colors: dict[int, str] = {}
        self.model_path = ModelCache(
            self.settings['model_cache'],
            url=self.settings['model_url'],
            expected_sha256=self.settings['model_sha256'],
            timeout=self.settings['model_timeout'],
        ).ensure()
        self.segmenter = PPHumanSegmenter(self.model_path)

    @staticmethod
    def _valid_bbox(value: Any) -> tuple[float, float, float, float] | None:
        if not isinstance(value, (tuple, list)) or len(value) != 4:
            return None
        try:
            bbox = tuple(float(item) for item in value)
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(item) for item in bbox) or bbox[2] <= 1 or bbox[3] <= 1:
            return None
        return bbox

    def render(
        self,
        frame: np.ndarray,
        state: Mapping[str, Any],
        faces: Sequence[Mapping[str, Any]] | None = None,
    ) -> np.ndarray:
        """DisplayState.active 전체와 captions를 현재 BGR 프레임에 합성한다."""
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError('BGR 3채널 프레임이 필요합니다.')
        if not isinstance(state, Mapping):
            raise ValueError('DisplayState는 매핑이어야 합니다.')
        active_raw = state.get('active', ())
        captions_raw = state.get('captions', ())
        active = [item for item in active_raw if isinstance(item, Mapping)] if isinstance(active_raw, Sequence) else []
        captions = [item for item in captions_raw if isinstance(item, Mapping)] if isinstance(captions_raw, Sequence) else []

        # 얼굴이 확인된 활성 화자는 분할 마스크를 우선하고, 나머지는 bbox 실루엣으로 그린다.
        face_items = [item for item in (faces or ()) if isinstance(item, Mapping)]
        for item in active:
            track = item.get('track_id')
            color = item.get('color')
            if isinstance(track, int) and isinstance(color, str):
                self._track_colors[track] = color

        visible_colors = {
            color.strip().upper(): color
            for item in active
            if isinstance((color := item.get('color')), str)
        }
        for face in face_items:
            track = face.get('track_id')
            color = self._track_colors.get(track) if isinstance(track, int) else None
            if self._valid_bbox(face.get('bbox')) is not None and isinstance(color, str):
                visible_colors[color.strip().upper()] = color
        single_visible_color = next(iter(visible_colors.values())) if len(visible_colors) == 1 else None
        display_captions = [
            {**item, 'color': single_visible_color}
            if not isinstance(item.get('color'), str) and single_visible_color is not None
            else item
            for item in captions
        ]

        # 실제 발화 상태는 변경하지 않고, 색상이 지정된 자막이 보이는 동안에만
        # 같은 트랙의 현재 얼굴을 UI 표시 대상으로 유지한다.
        caption_colors = {
            color.strip().upper()
            for item in display_captions
            if isinstance((color := item.get('color')), str)
        }
        active_tracks = {
            item.get('track_id') for item in active
            if isinstance(item.get('track_id'), int)
        }
        held = []
        for face in face_items:
            track = face.get('track_id')
            bbox = self._valid_bbox(face.get('bbox'))
            color = self._track_colors.get(track) if isinstance(track, int) else None
            if (
                isinstance(track, int)
                and track not in active_tracks
                and bbox is not None
                and isinstance(color, str)
                and color.strip().upper() in caption_colors
            ):
                held.append({'track_id': track, 'bbox': bbox, 'color': color})
        rendered_active = [*active, *held]
        active_by_track = {
            item.get('track_id'): item for item in rendered_active
            if isinstance(item.get('track_id'), int) and self._valid_bbox(item.get('bbox')) is not None
        }
        # 비활성 얼굴도 경계에 포함해야 서로 다른 사람의 마스크가 합쳐지지 않는다.
        # 스냅샷 순서는 어댑터가 제공한 화면 순서를 유지하고, 유효한 얼굴만 상한에 포함한다.
        mask_faces = []
        for face in face_items:
            track = face.get('track_id')
            bbox = self._valid_bbox(face.get('bbox'))
            if bbox is not None:
                mask_faces.append({'track_id': track, 'bbox': bbox})
            if len(mask_faces) >= self.max_people:
                break

        outlined: set[int] = set()
        if mask_faces:
            try:
                now = time.perf_counter()
                masks = self.mask_cache.masks_for(frame, mask_faces, now, self.segmenter)
                self._last_render_at = now
                occupied_union = np.zeros(frame.shape[:2], dtype=np.uint8)
                for mask in masks:
                    if isinstance(mask, np.ndarray) and mask.shape == occupied_union.shape:
                        occupied_union = np.maximum(occupied_union, np.where(mask > 0, 255, 0).astype(np.uint8))
                for face, mask in zip(mask_faces, masks):
                    track = face.get('track_id')
                    active_item = active_by_track.get(track)
                    color = active_item.get('color') if active_item else None
                    if isinstance(track, int) and isinstance(color, str) and cv2.countNonZero(mask):
                        draw_mask_outline(
                            frame, mask, color, self.neon_style,
                            occupied_mask=occupied_union,
                        )
                        outlined.add(track)
            except (cv2.error, RuntimeError, ValueError):
                # 모델 출력이 일시적으로 유효하지 않아도 bbox 폴백으로 표시를 유지한다.
                self.mask_cache.clear()
        else:
            self.mask_cache.clear()

        fallback = []
        for item in rendered_active:
            track = item.get('track_id')
            if isinstance(track, int) and track in outlined:
                continue
            if self._valid_bbox(item.get('bbox')) is not None and isinstance(item.get('color'), str):
                fallback.append(item)
        draw_active_speakers(frame, fallback, self.neon_style)

        visible_captions = display_captions if display_captions else (captions_for_active(active) if self.status_caption else [])
        draw_caption_panels(
            frame, visible_captions, style=self.caption_style,
            font_data=self.font_data, max_captions=self.max_captions,
        )
        return frame
