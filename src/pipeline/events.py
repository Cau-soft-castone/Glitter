"""README의 모듈 간 데이터 형식. 시간은 세션 시작 기준 초."""
from typing import TypedDict


class SpeakerEvent(TypedDict):
    t_start: float
    t_end: float
    track_id: int
    score: float
    bbox: tuple[float, float, float, float]


class CaptionEvent(TypedDict):
    t_start: float
    t_end: float
    text: str


class ActiveSpeaker(TypedDict):
    track_id: int
    bbox: tuple[float, float, float, float]
    color: str


class DisplayCaption(TypedDict):
    text: str
    color: str | None
    overlap_colors: list[str]


class DisplayState(TypedDict):
    active: list[ActiveSpeaker]
    captions: list[DisplayCaption]
