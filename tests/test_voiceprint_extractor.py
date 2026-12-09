"""실제 모델 로딩 없이 sherpa 경계·ready·수치 검사를 검증한다."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, mock_open, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from voiceprint import SherpaExtractor


class ExtractorTests(unittest.TestCase):
    def make_extractor(self, vector=(3., 4.), ready=True):
        model = MagicMock()
        model.is_ready.return_value = ready
        model.compute.return_value = vector
        module = SimpleNamespace(SpeakerEmbeddingExtractor=MagicMock(return_value=model),
                                 SpeakerEmbeddingExtractorConfig=MagicMock())
        with patch.dict(sys.modules, sherpa_onnx=module), \
             patch('voiceprint.extractor.Path.is_file', return_value=True), \
             patch('voiceprint.extractor.Path.stat', return_value=SimpleNamespace(st_size=2048)), \
             patch('voiceprint.extractor.Path.open', mock_open(read_data=b'onnx')):
            extractor = SherpaExtractor('/fake/model.onnx', num_threads=1)
        return extractor, model, module

    def test_cpu_upfront_ready_check_and_normalized_finite_vector(self):
        extractor, model, module = self.make_extractor()
        self.assertTrue(extractor.available)
        self.assertEqual(module.SpeakerEmbeddingExtractor.call_count, 1)
        self.assertEqual(module.SpeakerEmbeddingExtractorConfig.call_args.kwargs['provider'], 'cpu')
        pcm = np.array([-32768, 0, 16384], dtype=np.int16)
        np.testing.assert_allclose(extractor.extract(pcm), [.6, .8])
        stream = model.create_stream.return_value
        args = stream.accept_waveform.call_args.args
        self.assertEqual(args[0], 16000)
        np.testing.assert_array_equal(args[1], [-1., 0., .5])
        stream.input_finished.assert_called_once()
        model.is_ready.assert_called_once_with(stream)
        self.assertEqual(module.SpeakerEmbeddingExtractor.call_count, 1)

    def test_not_ready_never_computes(self):
        extractor, model, _ = self.make_extractor(ready=False)
        with self.assertRaisesRegex(ValueError, 'extractor_not_ready'):
            extractor.extract(np.ones(100, dtype=np.int16))
        model.compute.assert_not_called()

    def test_invalid_model_vectors_rejected(self):
        for vector in ([0, 0], [float('nan'), 1], [float('inf')], [[1, 0]], []):
            extractor, _, _ = self.make_extractor(vector=vector)
            with self.assertRaises(ValueError):
                extractor.extract(np.ones(100, dtype=np.int16))

    def test_missing_model_degrades_without_raising(self):
        extractor = SherpaExtractor('/does-not-exist/voiceprint.onnx')
        self.assertFalse(extractor.available)
        self.assertEqual(extractor.failure_reason, 'model_unavailable')
        with self.assertRaisesRegex(ValueError, 'model_unavailable'):
            extractor.extract(np.ones(100, dtype=np.int16))

    def test_lfs_pointer_is_not_sent_to_native_model(self):
        with patch('voiceprint.extractor.Path.is_file', return_value=True), \
             patch('voiceprint.extractor.Path.stat', return_value=SimpleNamespace(st_size=2048)), \
             patch('voiceprint.extractor.Path.open', mock_open(read_data=b'version https://git-lfs.github.com/spec/v1')):
            extractor = SherpaExtractor('/fake/model.onnx')
        self.assertFalse(extractor.available)


if __name__ == '__main__':
    unittest.main()
