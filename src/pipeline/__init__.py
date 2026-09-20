"""화자·자막 이벤트를 화면 상태로 연결하는 뼈대."""
from .core import Pipeline
from .events import CaptionEvent, DisplayState, SpeakerEvent

__all__ = ['Pipeline', 'SpeakerEvent', 'CaptionEvent', 'DisplayState']
