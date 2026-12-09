"""비동기 점수 계산: 결과가 다음 틱에 이벤트로 나오고, 동기 모드와 같은 이벤트를 만드는지."""
import sys, time, unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from asd.pipeline_adapter import ASDAdapter
from concurrent.futures import ThreadPoolExecutor

RESULT = {7: (np.array([500.4, 500.44, 500.48]), np.array([0.9, 0.8, 0.7]), np.array([True, True, True]))}
SETTINGS = dict(eval_interval=0.3, min_window=0.3, eval_window=1.5, face_max_age=0.5, min_face_px=64)

def make(async_eval):
    a = ASDAdapter.__new__(ASDAdapter)
    a.settings = dict(SETTINGS, async_eval=async_eval); a.origin = 500
    a.audio_end = a.video_end = 1; a.emitted_end = 0
    a.boxes = {7: ((1, 2, 100, 100), 1)}; a.speech = deque([(0, 1)]); a.detector = object()
    a.async_eval = async_eval; a._executor = ThreadPoolExecutor(max_workers=1) if async_eval else None
    a._pending = None; a._ready = []
    return a

class AsyncEvalTests(unittest.TestCase):
    def test_async_matches_sync(self):
        with patch('asd.pipeline_adapter.asd_patches.evaluate_frames', return_value=RESULT), \
             patch('asd.pipeline_adapter.asd_patches.snapshot_buffers', return_value={}):
            sync = make(False)._evaluate()
            a = make(True)
            first = a._evaluate()                     # 제출만 되고 아직 결과 없음
            self.assertEqual(first, [])
            self.assertIsNotNone(a._pending)
            a._pending[0].result(timeout=2)
            a.audio_end = a.video_end = 1.2            # 다음 틱(간격 미달이라 제출은 안 됨)
            later = a._evaluate()
            self.assertEqual(later, sync)
            self.assertEqual(a._evaluate(), [])        # 중복 반환 없음
            self.assertEqual(a.finish(), [])

    def test_finish_waits_for_pending(self):
        with patch('asd.pipeline_adapter.asd_patches.evaluate_frames', return_value=RESULT), \
             patch('asd.pipeline_adapter.asd_patches.snapshot_buffers', return_value={}):
            a = make(True); a._evaluate()
            events = a.finish()
            self.assertEqual([e['track_id'] for e in events], [7, 7, 7])

if __name__ == '__main__':
    unittest.main()
