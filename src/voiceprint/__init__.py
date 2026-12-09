"""세션 메모리에서만 동작하는 실험용 성문 등록 코어.

제품 UI와 원래 얼굴 track은 변경하지 않는다. 임계값은 검증 전 실험값이다.
"""
from .core import ExtractionJob, VoiceprintConfig, VoiceprintCore, VoiceprintResult
from .extractor import SherpaExtractor
from .worker import ShadowWorker

__all__ = ['VoiceprintConfig', 'VoiceprintCore', 'SherpaExtractor', 'ShadowWorker',
           'ExtractionJob', 'VoiceprintResult']
