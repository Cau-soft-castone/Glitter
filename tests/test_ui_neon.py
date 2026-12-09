"""UI 네온 테두리의 외곽 합성 계약을 검증한다."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ui.neon_renderer import draw_active_speakers, draw_mask_outline, draw_silhouette


class NeonRendererTests(unittest.TestCase):
    def test_silhouette_changes_exterior_only(self):
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        before = frame.copy()
        draw_silhouette(frame, (250, 100, 100, 120), '#55E7AC')
        self.assertTrue(np.any(frame != before))
        self.assertTrue(np.array_equal(frame[145:175, 285:315], before[145:175, 285:315]))

    def test_multiple_active_speakers_are_not_limited_to_two(self):
        frame = np.zeros((480, 900, 3), dtype=np.uint8)
        active = [
            {'track_id': i, 'bbox': (40 + i * 280, 100, 80, 100), 'color': '#55E7AC'}
            for i in range(3)
        ]
        draw_active_speakers(frame, active)
        self.assertTrue(np.any(frame[:, :250]))
        self.assertTrue(np.any(frame[:, 250:550]))
        self.assertTrue(np.any(frame[:, 550:]))

    def test_mask_outline_does_not_fill_person(self):
        frame = np.zeros((200, 300, 3), dtype=np.uint8)
        mask = np.zeros((200, 300), dtype=np.uint8)
        mask[40:180, 80:220] = 255
        draw_mask_outline(frame, mask, '#55E7AC')
        self.assertFalse(np.any(frame[60:160, 100:200]))
        self.assertTrue(np.any(frame[35:40, 80:220]))

    def test_union_mask_suppresses_internal_split_seam(self):
        first = np.zeros((200, 300), dtype=np.uint8)
        second = np.zeros_like(first)
        first[40:160, 60:150] = 255
        second[40:160, 150:240] = 255
        union = np.maximum(first, second)
        without_union = np.zeros((200, 300, 3), dtype=np.uint8)
        with_union = np.zeros_like(without_union)
        draw_mask_outline(without_union, first, '#55E7AC')
        draw_mask_outline(with_union, first, '#55E7AC', occupied_mask=union)
        # 중앙 세로 경계는 두 사람의 점유 영역 안이므로 선·광원이 없어야 한다.
        self.assertGreater(int(without_union[60:140, 150:155].sum()), 0)
        self.assertEqual(int(with_union[60:140, 150:155].sum()), 0)
        # 실제 왼쪽 외곽선과 광원은 union 적용 전과 동일하다.
        self.assertTrue(np.array_equal(without_union[:, :55], with_union[:, :55]))


if __name__ == '__main__':
    unittest.main()
