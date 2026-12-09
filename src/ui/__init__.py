"""DisplayState를 실제 영상 프레임으로 합성하는 UI 경계."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from .renderer import UIRenderer

_renderer: 'UIRenderer | None' = None


def initialize(config: Mapping[str, Any]) -> 'UIRenderer':
    """UI 모델과 스타일을 루프 시작 전에 준비한다."""
    from .renderer import UIRenderer

    global _renderer
    _renderer = UIRenderer(config)
    return _renderer


def validate_ui_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """UI 설정 검증을 지연 import로 제공한다."""
    from .renderer import validate_ui_config as validate

    return validate(config)


def render(
    frame: np.ndarray,
    state: Mapping[str, Any],
    faces: Sequence[Mapping[str, Any]] | None = None,
) -> np.ndarray:
    """초기화된 UI로 한 프레임을 합성한다."""
    if _renderer is None:
        raise RuntimeError('UI가 초기화되지 않았습니다. 먼저 initialize(config)를 호출하세요.')
    return _renderer.render(frame, state, faces)


__all__ = ['initialize', 'render', 'validate_ui_config']
