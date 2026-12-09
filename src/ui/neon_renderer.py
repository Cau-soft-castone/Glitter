"""화자 상태를 인물 외곽 네온 테두리로 그리는 독립 UI 렌더러."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

import cv2
import numpy as np


@dataclass(frozen=True)
class NeonStyle:
    """720p 기준의 외곽선·확산광 모양."""

    outline_padding: int = 8
    outline_width: int = 3
    glow_sigma: float = 8.0
    glow_alpha: float = 0.78
    line_alpha: float = 1.0


DEFAULT_STYLE = NeonStyle()


def hex_to_bgr(color: str) -> tuple[int, int, int]:
    """#RRGGBB 색상을 OpenCV BGR 색상으로 바꾼다."""
    if not isinstance(color, str) or len(color) != 7 or not color.startswith('#'):
        raise ValueError('색상은 #RRGGBB 형식이어야 합니다.')
    try:
        red = int(color[1:3], 16)
        green = int(color[3:5], 16)
        blue = int(color[5:7], 16)
    except ValueError as exc:
        raise ValueError('색상은 #RRGGBB 형식이어야 합니다.') from exc
    return blue, green, red


def _scale_for_face(width: float, height: float) -> float:
    return float(np.clip(min(width, height) / 170.0, 0.60, 1.45))


def _kernel(radius: int) -> np.ndarray:
    size = max(1, radius) * 2 + 1
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _silhouette_bounds(
    bbox: tuple[float, float, float, float],
    frame_width: int,
    frame_height: int,
    margin: int,
) -> tuple[int, int, int, int] | None:
    x, y, width, height = bbox
    if width <= 1 or height <= 1:
        return None
    center_x = x + width / 2
    left = int(np.floor(center_x - width * 1.35 - margin))
    right = int(np.ceil(center_x + width * 1.35 + margin))
    top = int(np.floor(y - height * 0.28 - margin))
    bottom = int(np.ceil(y + height * 3.65 + margin))
    left, top = max(0, left), max(0, top)
    right, bottom = min(frame_width, right), min(frame_height, bottom)
    if right - left < 2 or bottom - top < 2:
        return None
    return left, top, right, bottom


def _person_mask(
    shape: tuple[int, int],
    bbox: tuple[float, float, float, float],
    offset_x: int,
    offset_y: int,
) -> np.ndarray:
    """얼굴 박스에서 머리·어깨가 이어진 상반신 실루엣을 근사한다."""
    roi_height, roi_width = shape
    x, y, width, height = bbox
    center_x = int(round(x + width / 2 - offset_x))
    face_y = y - offset_y
    mask = np.zeros((roi_height, roi_width), dtype=np.uint8)

    head_center = (center_x, int(round(face_y + height * 0.53)))
    head_axes = (max(1, int(round(width * 0.68))), max(1, int(round(height * 0.74))))
    cv2.ellipse(mask, head_center, head_axes, 0, 0, 360, 255, -1, cv2.LINE_AA)

    shoulder_center = (center_x, int(round(face_y + height * 2.15)))
    shoulder_axes = (max(1, int(round(width * 1.18))), max(1, int(round(height * 1.38))))
    cv2.ellipse(mask, shoulder_center, shoulder_axes, 0, 0, 360, 255, -1, cv2.LINE_AA)

    neck_left = int(round(center_x - width * 0.54))
    neck_right = int(round(center_x + width * 0.54))
    neck_top = int(round(face_y + height * 0.55))
    neck_bottom = int(round(face_y + height * 2.05))
    cv2.rectangle(mask, (neck_left, neck_top), (neck_right, neck_bottom), 255, -1, cv2.LINE_AA)
    return mask


def binary_mask(mask: np.ndarray) -> np.ndarray:
    """0/255 uint8 마스크. uint8 이면 OpenCV threshold(전체 프레임 기준 numpy where 의 약 1/5 비용), 그 외 dtype 은 numpy."""
    if mask.dtype == np.uint8:
        return cv2.threshold(mask, 0, 255, cv2.THRESH_BINARY)[1]
    return np.where(mask > 0, 255, 0).astype(np.uint8)


def _blend_bgr(roi: np.ndarray, alpha_mask: np.ndarray, solid: np.ndarray, alpha: float) -> None:
    """roi 를 제자리에서 solid(단색 이미지) 쪽으로 alpha_mask/255*alpha 만큼 섞는다.
    11/10: numpy float32 세 번(프레임당 8.7ms, 점등 시 fps 절반 추락의 주범) → cv2.blendLinear. 결과 차이 ±1."""
    weight = alpha_mask.astype(np.float32) * (float(alpha) / 255.0)
    if not np.any(weight):
        return
    roi[:] = cv2.blendLinear(roi, solid, 1.0 - weight, weight)


_HALF_RES_GLOW_PX = 200 * 200     # 이보다 큰 영역의 확산광은 절반 해상도로 만든다 (dilate·blur 비용 약 1/4, 블러라 눈에 띄지 않음)


def _masked_zero(image: np.ndarray, mask: np.ndarray) -> None:
    """mask>0 인 곳을 0 으로 (제자리)."""
    cv2.bitwise_and(image, cv2.bitwise_not(mask), dst=image)


def _draw_outline(
    frame: np.ndarray,
    binary: np.ndarray,
    color: str,
    style: NeonStyle,
    occupied_mask: np.ndarray | None = None,
) -> None:
    points = cv2.findNonZero(binary)
    if points is None:
        return
    x, y, width, height = cv2.boundingRect(points)
    margin = style.outline_padding + int(np.ceil(style.glow_sigma * 3)) + style.outline_width
    left, top = max(0, x - margin), max(0, y - margin)
    right = min(frame.shape[1], x + width + margin)
    bottom = min(frame.shape[0], y + height + margin)
    roi = frame[top:bottom, left:right]
    mask = binary[top:bottom, left:right]
    mask = binary_mask(mask)                        # 0/255 보장 (bitwise 연산용)
    roi_h, roi_w = mask.shape

    occupied = None
    if occupied_mask is not None:
        occupied = binary_mask(occupied_mask[top:bottom, left:right])
    # 선(얇음)은 원래 해상도. 활성·비활성 사람의 분할 경계는 전체 점유 영역 내부이므로 그 선·광원은 지우고 바깥 윤곽만 남긴다.
    line_source = cv2.subtract(cv2.dilate(mask, _kernel(style.outline_width)), mask)
    if occupied is not None:
        _masked_zero(line_source, occupied)
    # 확산광(넓음): 큰 영역이면 절반 해상도에서 dilate·blur 하고 올린다
    if roi_h * roi_w >= _HALF_RES_GLOW_PX:
        small_size = ((roi_w + 1) // 2, (roi_h + 1) // 2)
        small = binary_mask(cv2.resize(mask, small_size, interpolation=cv2.INTER_AREA))
        glow_small = cv2.subtract(cv2.dilate(small, _kernel(max(1, style.outline_padding // 2))), small)
        if occupied is not None:
            _masked_zero(glow_small, binary_mask(cv2.resize(occupied, small_size, interpolation=cv2.INTER_AREA)))
        glow_small = cv2.GaussianBlur(glow_small, (0, 0), sigmaX=max(0.5, style.glow_sigma / 2.0))
        glow = cv2.resize(glow_small, (roi_w, roi_h), interpolation=cv2.INTER_LINEAR)
    else:
        glow_source = cv2.subtract(cv2.dilate(mask, _kernel(style.outline_padding)), mask)
        if occupied is not None:
            _masked_zero(glow_source, occupied)
        glow = cv2.GaussianBlur(glow_source, (0, 0), sigmaX=style.glow_sigma, sigmaY=style.glow_sigma)
    near_glow = cv2.GaussianBlur(line_source, (0, 0), sigmaX=max(1.0, style.glow_sigma / 3.0))
    _masked_zero(glow, mask)
    _masked_zero(near_glow, mask)
    if occupied is not None:
        _masked_zero(glow, occupied)
        _masked_zero(near_glow, occupied)

    solid = np.empty_like(roi)
    solid[:] = hex_to_bgr(color)
    _blend_bgr(roi, glow, solid, style.glow_alpha)
    _blend_bgr(roi, near_glow, solid, style.glow_alpha * 0.72)
    _blend_bgr(roi, line_source, solid, style.line_alpha)


def draw_silhouette(
    frame: np.ndarray,
    bbox: tuple[float, float, float, float],
    color: str,
    style: NeonStyle = DEFAULT_STYLE,
) -> None:
    """프레임을 제자리에서 갱신한다. 실루엣 내부는 덮지 않고 외부에만 빛을 낸다."""
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError('BGR 3채널 프레임이 필요합니다.')
    x, y, width, height = (float(value) for value in bbox)
    if width <= 1 or height <= 1:
        return

    scale = _scale_for_face(width, height)
    padding = max(3, int(round(style.outline_padding * scale)))
    line_width = max(1, int(round(style.outline_width * scale)))
    glow_sigma = max(1.0, style.glow_sigma * scale)
    scaled_style = NeonStyle(padding, line_width, glow_sigma, style.glow_alpha, style.line_alpha)
    margin = padding + int(np.ceil(glow_sigma * 3)) + line_width
    frame_height, frame_width = frame.shape[:2]
    bounds = _silhouette_bounds((x, y, width, height), frame_width, frame_height, margin)
    if bounds is None:
        return
    left, top, right, bottom = bounds
    roi = frame[top:bottom, left:right]
    person = _person_mask(roi.shape[:2], (x, y, width, height), left, top)
    _draw_outline(frame, np.pad(person, ((top, frame_height - bottom), (left, frame_width - right))), color, scaled_style)


def draw_mask_outline(
    frame: np.ndarray,
    person_mask: np.ndarray,
    color: str,
    style: NeonStyle = DEFAULT_STYLE,
    occupied_mask: np.ndarray | None = None,
) -> None:
    """픽셀 단위 인물 마스크의 바깥쪽에만 네온 테두리를 그린다."""
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError('BGR 3채널 프레임이 필요합니다.')
    if person_mask.shape != frame.shape[:2]:
        raise ValueError('인물 마스크 크기는 프레임과 같아야 합니다.')
    if occupied_mask is not None and occupied_mask.shape != frame.shape[:2]:
        raise ValueError('전체 점유 마스크 크기는 프레임과 같아야 합니다.')
    _draw_outline(frame, binary_mask(person_mask), color, style, occupied_mask=occupied_mask)


def draw_active_speakers(
    frame: np.ndarray,
    active_speakers: Iterable[Mapping[str, object]],
    style: NeonStyle = DEFAULT_STYLE,
) -> np.ndarray:
    """DisplayState.active 호환 목록을 프레임에 렌더링하고 같은 프레임을 반환한다."""
    for speaker in active_speakers:
        bbox = speaker.get('bbox')
        color = speaker.get('color')
        if not isinstance(bbox, (tuple, list)) or len(bbox) != 4 or not isinstance(color, str):
            continue
        try:
            draw_silhouette(frame, tuple(float(value) for value in bbox), color, style)
        except (TypeError, ValueError):
            continue
    return frame
