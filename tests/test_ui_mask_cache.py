"""인물 분할 마스크 캐시의 갱신 규칙을 검증한다."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ui.mask_cache import MaskCache
from ui.human_segmenter import split_people_by_faces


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

    def test_higher_neighbor_shoulder_is_not_owned_by_lower_face(self):
        person = np.full((720, 1080), 255, dtype=np.uint8)
        faces = [
            {'track_id': 3, 'bbox': (407, 382, 165, 177)},
            {'track_id': 1, 'bbox': (791, 203, 180, 167)},
        ]
        middle, right = split_people_by_faces(person, faces)
        self.assertEqual(int(middle[400, 500]), 255)
        self.assertEqual(int(middle[500, 650]), 0)
        self.assertEqual(int(right[500, 650]), 255)

    def test_equal_height_faces_keep_center_split(self):
        person = np.full((120, 300), 255, dtype=np.uint8)
        left, right = split_people_by_faces(person, [
            {'track_id': 1, 'bbox': (50, 20, 40, 40)},
            {'track_id': 2, 'bbox': (210, 20, 40, 40)},
        ])
        self.assertEqual(int(left[70, 149]), 255)
        self.assertEqual(int(left[70, 150]), 0)
        self.assertEqual(int(right[70, 150]), 255)


if __name__ == '__main__':
    unittest.main()
