"""두 노트북 중계: 합성 영상을 브라우저로 내보내고, 타이핑 문장을 받아 비장애인 쪽 화면에 띄운다."""
from .server import RelayServer, validate_relay_config

__all__ = ['RelayServer', 'validate_relay_config']
