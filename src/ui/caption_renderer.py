"""DisplayState.captions 호환 자막 패널 렌더러."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Mapping, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


FONT_CANDIDATES = (
    Path('/System/Library/Fonts/AppleSDGothicNeo.ttc'),
    Path('/System/Library/Fonts/Supplemental/AppleGothic.ttf'),
    Path('/System/Library/Fonts/Supplemental/Arial Unicode.ttf'),
    Path('/Library/Fonts/Arial Unicode.ttf'),
    Path('/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc'),
    Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
    Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
)
DEFAULT_FONT = FONT_CANDIDATES[0]


@dataclass(frozen=True)
class CaptionStyle:
    font_size: int = 24
    max_width_ratio: float = 0.76
    padding_x: int = 25
    padding_y: int = 11
    gap: int = 8
    bottom_margin: int = 42
    radius: int = 15
    border_width: int = 3
    glow_radius: int = 9
    background_alpha: int = 205
    neutral_color: str = '#CDD4DE'


DEFAULT_STYLE = CaptionStyle()


def find_font_path(candidates: Sequence[Path | str] = FONT_CANDIDATES) -> Path:
    """한국어를 지원할 가능성이 높은 시스템 글꼴을 순서대로 찾는다."""
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path
    raise FileNotFoundError('한국어 자막을 그릴 시스템 글꼴을 찾을 수 없습니다.')


select_font = find_font_path


def load_font_data(font_path: Path | str | None = None) -> bytes:
    """렌더 루프 밖에서 재사용할 글꼴 바이트를 읽는다."""
    path = Path(font_path).expanduser() if font_path is not None else find_font_path()
    if not path.is_file():
        raise FileNotFoundError(f'자막 글꼴을 찾을 수 없습니다: {path}')
    data = path.read_bytes()
    if not data:
        raise ValueError(f'자막 글꼴 파일이 비어 있습니다: {path}')
    return data


def _rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    if not isinstance(hex_color, str) or len(hex_color) != 7 or not hex_color.startswith('#'):
        raise ValueError('색상은 #RRGGBB 형식이어야 합니다.')
    try:
        return int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16), alpha
    except ValueError as exc:
        raise ValueError('색상은 #RRGGBB 형식이어야 합니다.') from exc


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.splitlines() or ['']:
        current = ''
        for char in paragraph:
            candidate = current + char
            if current and draw.textlength(candidate, font=font) > max_width:
                lines.append(current.rstrip())
                current = char.lstrip()
            else:
                current = candidate
        lines.append(current or ' ')
    return lines


@lru_cache(maxsize=32)
def _caption_overlay(
    width: int,
    height: int,
    caption_key: tuple[tuple[str, str | None], ...],
    style: CaptionStyle,
    font_data: bytes,
) -> np.ndarray:
    scale = max(0.65, min(1.5, width / 1080.0))
    font = ImageFont.truetype(BytesIO(font_data), max(12, round(style.font_size * scale)))
    max_panel_width = int(width * style.max_width_ratio)
    pad_x = round(style.padding_x * scale)
    pad_y = round(style.padding_y * scale)
    line_gap = max(3, round(5 * scale))

    probe = Image.new('RGBA', (width, height))
    probe_draw = ImageDraw.Draw(probe)
    layouts: list[tuple[list[str], int, int, str]] = []
    for text, requested_color in caption_key:
        lines = _wrap_text(probe_draw, text, font, max_panel_width - pad_x * 2)
        bounds = [probe_draw.textbbox((0, 0), line, font=font) for line in lines]
        text_width = max(box[2] - box[0] for box in bounds)
        line_height = max(box[3] - box[1] for box in bounds)
        panel_width = min(max_panel_width, max(round(width * 0.38), text_width + pad_x * 2))
        panel_height = line_height * len(lines) + line_gap * (len(lines) - 1) + pad_y * 2
        color = requested_color if isinstance(requested_color, str) else style.neutral_color
        layouts.append((lines, panel_width, panel_height, color))

    gap = round(style.gap * scale)
    total_height = sum(item[2] for item in layouts) + gap * (len(layouts) - 1)
    y = height - round(style.bottom_margin * scale) - total_height
    glow = Image.new('RGBA', (width, height))
    glow_draw = ImageDraw.Draw(glow)
    panels = Image.new('RGBA', (width, height))
    panel_draw = ImageDraw.Draw(panels)

    for lines, panel_width, panel_height, color in layouts:
        x = (width - panel_width) // 2
        box = (x, y, x + panel_width, y + panel_height)
        radius = round(style.radius * scale)
        border_width = max(2, round(style.border_width * scale))
        glow_draw.rounded_rectangle(box, radius=radius, outline=_rgba(color, 220), width=border_width + 2)
        panel_draw.rounded_rectangle(
            box,
            radius=radius,
            fill=(8, 12, 19, style.background_alpha),
            outline=_rgba(color),
            width=border_width,
        )
        line_bounds = [panel_draw.textbbox((0, 0), line, font=font) for line in lines]
        line_height = max(item[3] - item[1] for item in line_bounds)
        text_y = y + pad_y
        for line, bounds in zip(lines, line_bounds):
            text_width = bounds[2] - bounds[0]
            panel_draw.text(
                ((width - text_width) / 2, text_y - bounds[1]),
                line,
                font=font,
                fill=(246, 248, 252, 255),
            )
            text_y += line_height + line_gap
        y += panel_height + gap

    glow = glow.filter(ImageFilter.GaussianBlur(max(2, round(style.glow_radius * scale))))
    overlay = Image.alpha_composite(glow, panels)
    result = np.asarray(overlay).copy()
    result.setflags(write=False)
    return result


def clear_caption_cache() -> None:
    _caption_overlay.cache_clear()


def caption_cache_info():
    return _caption_overlay.cache_info()


def draw_caption_panels(
    frame: np.ndarray,
    captions: Sequence[Mapping[str, object]],
    style: CaptionStyle = DEFAULT_STYLE,
    font_path: Path | str | None = None,
    font_data: bytes | None = None,
    max_captions: int = 3,
) -> np.ndarray:
    """최근 자막을 하단 중앙에 쌓아 그리고 같은 BGR 프레임을 반환한다."""
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError('BGR 3채널 프레임이 필요합니다.')
    if isinstance(max_captions, bool) or not isinstance(max_captions, int) or max_captions <= 0:
        raise ValueError('max_captions는 양의 정수여야 합니다.')
    caption_key = tuple(
        (
            str(caption.get('text', '')).strip(),
            caption.get('color') if isinstance(caption.get('color'), str) else None,
        )
        for caption in captions[-max_captions:]
        if str(caption.get('text', '')).strip()
    )
    if not caption_key:
        return frame

    if font_data is None:
        font_data = load_font_data(font_path)
    elif not isinstance(font_data, bytes) or not font_data:
        raise ValueError('font_data는 비어 있지 않은 bytes여야 합니다.')
    height, width = frame.shape[:2]
    overlay = _caption_overlay(width, height, caption_key, style, font_data)
    alpha = overlay[:, :, 3:4].astype(np.float32) / 255.0
    overlay_bgr = overlay[:, :, :3][:, :, ::-1].astype(np.float32)
    frame[:] = (frame.astype(np.float32) * (1.0 - alpha) + overlay_bgr * alpha).astype(np.uint8)
    return frame
