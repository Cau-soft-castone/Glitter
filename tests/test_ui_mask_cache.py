"""인물 분할 마스크 캐시의 갱신 규칙을 검증한다."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ui.mask_cache import MaskCache


class FakeSegmenter:
    def __init__(self):
        self.calls = 0

    def segment(self, frame):
        self.calls += 1
        return np.full(frame.shape[:2], 255, dtype=np.uint8)


class MaskCacheTests(unittest.TestCase):
    def test_reuses_until_interval_and_refreshes_on_track_change(self):
        cache = MaskCache(15)
        segmenter = FakeSegmenter()
        frame = np.zeros((100, 200, 3), dtype=np.uint8)
        faces = [{'track_id': 1, 'bbox': (10, 10, 40, 40)}]
        first = cache.masks_for(frame, faces, 1.0, segmenter)
        second = cache.masks_for(frame, faces, 1.03, segmenter)
        self.assertIs(first, second)
        self.assertEqual(segmenter.calls, 1)
        cache.masks_for(frame, faces, 1.08, segmenter)
        self.assertEqual(segmenter.calls, 2)
        cache.masks_for(frame, [{'track_id': 2, 'bbox': (10, 10, 40, 40)}], 1.09, segmenter)
        self.assertEqual(segmenter.calls, 3)


if __name__ == '__main__':
    unittest.main()
