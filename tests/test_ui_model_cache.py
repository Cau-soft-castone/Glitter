"""PP-HumanSeg 모델 캐시의 재사용·검증·실패 정리를 검증한다."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ui.human_segmenter import MODEL_FILENAME, ensure_model


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self, _size=-1):
        payload, self.payload = self.payload, b''
        return payload

    def close(self):
        pass


class ModelCacheTests(unittest.TestCase):
    def test_valid_cache_is_reused_without_download(self):
        payload = b'valid model bytes'
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            calls = []

            def opener(*_args, **_kwargs):
                calls.append(True)
                return _Response(payload)

            first = ensure_model(folder, url='https://example.invalid/model', expected_sha256=digest, opener=opener)
            second = ensure_model(
                folder, url='https://example.invalid/model', expected_sha256=digest,
                opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('재다운로드됨')),
            )
            self.assertEqual(first, second)
            self.assertEqual(len(calls), 1)

    def test_download_hash_is_verified_before_replace(self):
        old = b'old cache'
        payload = b'new model bytes'
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / MODEL_FILENAME
            destination.write_bytes(old)
            result = ensure_model(
                folder, url='https://example.invalid/model', expected_sha256=digest,
                opener=lambda *_args, **_kwargs: _Response(payload),
            )
            self.assertEqual(result.read_bytes(), payload)
            self.assertFalse(list(Path(folder).glob('*.part')))

    def test_hash_failure_keeps_existing_file_and_cleans_part(self):
        old = b'old cache'
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / MODEL_FILENAME
            destination.write_bytes(old)
            with self.assertRaises(ValueError):
                ensure_model(
                    folder, url='https://example.invalid/model', expected_sha256='0' * 64,
                    opener=lambda *_args, **_kwargs: _Response(b'wrong bytes'),
                )
            self.assertEqual(destination.read_bytes(), old)
            self.assertFalse(list(Path(folder).glob('*.part')))

    def test_lfs_pointer_is_rejected_and_preserves_existing_cache(self):
        old = b'old cache'
        pointer = b'version https://git-lfs.github.com/spec/v1\noid sha256:deadbeef\nsize 123\n'
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / MODEL_FILENAME
            destination.write_bytes(old)
            with self.assertRaisesRegex(ValueError, 'Git LFS 포인터'):
                ensure_model(
                    folder, url='https://example.invalid/model', expected_sha256='0' * 64,
                    opener=lambda *_args, **_kwargs: _Response(pointer),
                )
            self.assertEqual(destination.read_bytes(), old)
            self.assertFalse(list(Path(folder).glob('*.part')))


if __name__ == '__main__':
    unittest.main()
