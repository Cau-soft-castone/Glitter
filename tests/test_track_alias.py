"""위치 기반 track_id 승계 — 같은 자리의 새 id 는 옛 id 를 물려받고, 서로 다른 두 사람은 합치지 않는다."""
import sys
import unittest
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from asd.track_alias import TrackAliaser, iou  # noqa: E402
from asd.pipeline_adapter import ASDAdapter  # noqa: E402

A = (100, 100, 120, 120)      # 왼쪽 자리
B = (600, 100, 120, 120)      # 오른쪽 자리
A2 = (110, 105, 118, 122)     # A 자리에서 조금 움직인 박스


class TrackAliaserTests(unittest.TestCase):
    def test_new_id_at_same_place_after_gap_inherits(self):
        al = TrackAliaser(0.3, 2.0)
        self.assertEqual(al.resolve([(1, A), (2, B)], 0.0), {1: 1, 2: 2})
        al.resolve([(2, B)], 0.5)                      # 1 이 잠깐 사라짐 (고개 돌림)
        self.assertEqual(al.resolve([(3, A2), (2, B)], 1.0), {3: 1, 2: 2})
        self.assertEqual(al.inherited, 1)
        self.assertEqual(al.stable(3), 1)

    def test_simultaneous_faces_never_merge(self):
        al = TrackAliaser(0.3, 2.0)
        al.resolve([(1, A)], 0.0)
        # 1 이 아직 보이는 동안 같은 자리 근처에 2 가 나타남 → 1 은 taken 이라 승계 없음
        self.assertEqual(al.resolve([(1, A), (2, A2)], 0.1), {1: 1, 2: 2})

    def test_gap_too_long_does_not_inherit(self):
        al = TrackAliaser(0.3, 2.0)
        al.resolve([(1, A)], 0.0)
        self.assertEqual(al.resolve([(2, A)], 3.0), {2: 2})

    def test_low_iou_does_not_inherit(self):
        al = TrackAliaser(0.3, 2.0)
        al.resolve([(1, A)], 0.0)
        self.assertEqual(al.resolve([(2, B)], 0.5), {2: 2})

    def test_original_id_returning_elsewhere_breaks_alias(self):
        al = TrackAliaser(0.3, 2.0)
        al.resolve([(1, A)], 0.0)
        self.assertEqual(al.resolve([(2, A2)], 0.5), {2: 1})     # 2 가 1 을 승계
        # 1 이 다른 자리에서 다시 나타남 → 두 얼굴이 id 1 로 모이므로 2 의 승계를 푼다
        self.assertEqual(al.resolve([(1, B), (2, A)], 1.0), {1: 1, 2: 2})
        self.assertEqual(al.stable(2), 2)
        self.assertEqual(al.resolve([(1, B), (2, A)], 1.1), {1: 1, 2: 2})

    def test_chain_inherits_root_id(self):
        al = TrackAliaser(0.3, 2.0)
        al.resolve([(1, A)], 0.0)
        al.resolve([(2, A2)], 0.5)
        al.resolve([], 1.0)
        self.assertEqual(al.resolve([(3, A)], 1.5), {3: 1})      # 2 가 아니라 뿌리 id 1

    def test_iou(self):
        self.assertAlmostEqual(iou(A, A), 1.0)
        self.assertEqual(iou(A, B), 0.0)
        self.assertGreater(iou(A, A2), 0.7)

    def test_validation(self):
        with self.assertRaises(ValueError):
            TrackAliaser(0, 2.0)
        with self.assertRaises(ValueError):
            TrackAliaser(0.3, -1)


class Face:
    def __init__(self, fid, box):
        self.id = fid
        self.face_rectangle = type('R', (), dict(zip(('x', 'y', 'width', 'height'), box)))()
        self.head_pose = None


class Detector:
    def __init__(self, frames):
        self.frames = iter(frames)

    def append_video(self, frame, ts):
        return next(self.frames)


class AdapterAliasTests(unittest.TestCase):
    def make(self, frames):
        a = ASDAdapter.__new__(ASDAdapter)
        a.settings = {'eval_interval': 10, 'eval_window': 1, 'min_window': 0.3, 'face_max_age': 0.5,
                      'min_face_px': 64, 'rel_margin': 0}
        a.origin = 0.0
        a.audio_end = a.video_end = a.emitted_end = 0.0
        a.boxes = {}; a.last_faces = []; a.speech = deque(); a.async_eval = False
        a._executor = None; a._pending = None; a._ready = []
        a.aliaser = TrackAliaser(0.3, 2.0)
        a.detector = Detector(frames)
        return a

    def test_last_faces_and_events_use_inherited_id(self):
        import numpy as np
        a = self.make([[Face(1, A)], [], [Face(5, A2)]])
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        a.video(frame, 0.0)
        a.video(frame, 0.3)
        a.video(frame, 0.6)
        self.assertEqual([f['track_id'] for f in a.last_faces], [1])
        self.assertIn(5, a.boxes)                       # DeepTalk 조회용 raw id 는 그대로
        a.speech.append((0.0, 1.0))
        ctx = {'start': 0.0, 'end': 0.6, 'emitted_end': 0.0, 'boxes': dict(a.boxes), 'speech': list(a.speech)}
        events = a._events_from({5: ([0.5], [1.0], [True])}, ctx)
        self.assertEqual([e['track_id'] for e in events], [1])


if __name__ == '__main__':
    unittest.main()
