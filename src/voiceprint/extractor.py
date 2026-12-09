"""DeepTalk에 의존하지 않는 독립 CPU 임베딩 추출기."""
from pathlib import Path
from threading import Lock

import numpy as np

from .core import SAMPLE_RATE, normalized_vector, pcm_array

DEFAULT_MODEL = '~/.cache/deeptalk_asd/wespeaker_zh_cnceleb_resnet34.onnx'


class SherpaExtractor:
    """생성 시 모델을 로드한다. 실패하면 available=False로 기능만 비활성화한다."""
    def __init__(self, model_path=DEFAULT_MODEL, num_threads=1):
        self.available = False
        self.failure_reason = None
        self._model = None
        self._lock = Lock()
        try:
            path = Path(model_path).expanduser()
            if type(num_threads) is not int or num_threads < 1:
                raise ValueError('invalid_num_threads')
            if not path.is_file() or path.stat().st_size < 1024:
                raise ValueError('model_missing_or_pointer')
            with path.open('rb') as model_file:
                if model_file.read(128).startswith(b'version https://git-lfs.github.com'):
                    raise ValueError('model_lfs_pointer')
            import sherpa_onnx
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(path), num_threads=num_threads, debug=False, provider='cpu')
            self._model = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            self.available = True
        except Exception:
            # 경로·모델 오류 내용을 제품 출력에 유출하지 않는다.
            self.failure_reason = 'model_unavailable'

    def extract(self, pcm):
        if not self.available:
            raise ValueError('model_unavailable')
        data = pcm_array(pcm)
        if not data.size:
            raise ValueError('extractor_not_ready')
        with self._lock:
            stream = self._model.create_stream()
            stream.accept_waveform(SAMPLE_RATE, data.astype(np.float32)/32768.)
            stream.input_finished()
            if not self._model.is_ready(stream):
                raise ValueError('extractor_not_ready')
            return normalized_vector(self._model.compute(stream))
