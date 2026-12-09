"""asd_patches patch 4 — SileroVAD 상태 초기화를 벽시계 대신 append_audio 의 create_time 으로 세는지."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src' / 'asd'))
import asd_patches  # noqa: E402
from deeptalk_asd.turn_detector.vad.silero_vad import SileroVAD, MODEL_RESET_STATES_TIME  # noqa: E402


class FakeVAD:
    """SileroVAD 와 같은 속성만 가진 가짜. _init_states 호출 횟수를 센다."""
    def __init__(self):
        self.resets = 0
        self._last_reset_time = 0.0

    def _init_states(self):
        self.resets += 1


class MaybeResetTimelineTest(unittest.TestCase):
    def setUp(self):
        asd_patches._orig["vad_maybe_reset"] = SileroVAD.maybe_reset
        self.addCleanup(asd_patches._orig.pop, "vad_maybe_reset", None)

    def test_counts_on_caller_timeline_not_wall_clock(self):
        vad = FakeVAD()
        # 벽시계가 아무리 흘러도 create_time 이 5초 안이면 초기화하지 않는다
        with mock.patch("deeptalk_asd.turn_detector.vad.silero_vad.time.time", side_effect=[0.0, 100.0, 200.0, 300.0]):
            for now in (10.0, 12.0, 14.9):
                vad._timeline_now = now
                asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 0)
        vad._timeline_now = 15.0                    # 10.0 기준 5초 도달
        asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 1)
        vad._timeline_now = 19.9
        asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 1)
        vad._timeline_now = 20.0
        asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 2)

    def test_time_going_backward_rebases_without_reset(self):
        vad = FakeVAD()
        vad._timeline_now = 100.0
        asd_patches._maybe_reset_timeline(vad)
        vad._timeline_now = 3.0                     # 새 파일 / origin 변경
        asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 0)
        vad._timeline_now = 3.0 + MODEL_RESET_STATES_TIME
        asd_patches._maybe_reset_timeline(vad)
        self.assertEqual(vad.resets, 1)

    def test_falls_back_to_original_when_no_create_time(self):
        vad = FakeVAD()                             # _timeline_now 없음
        with mock.patch("deeptalk_asd.turn_detector.vad.silero_vad.time.time", return_value=1000.0):
            asd_patches._maybe_reset_timeline(vad)  # 원본: time.time() - 0.0 >= 5 → 초기화
        self.assertEqual(vad.resets, 1)
        self.assertEqual(vad._last_reset_time, 1000.0)


class AppendAudioWrapperTest(unittest.TestCase):
    def test_wrapper_passes_create_time_to_vad_then_calls_original(self):
        calls = []
        asd_patches._orig["asd_append_audio"] = lambda self, af, ct=None: calls.append((af, ct)) or "utt"
        self.addCleanup(asd_patches._orig.pop, "asd_append_audio", None)
        vad = FakeVAD()
        asd = mock.Mock()
        asd._turn_detector._vad = vad
        out = asd_patches._asd_append_audio_timeline(asd, "frame", 42.5)
        self.assertEqual(out, "utt")
        self.assertEqual(calls, [("frame", 42.5)])
        self.assertEqual(vad._timeline_now, 42.5)

    def test_apply_and_revert_swap_methods(self):
        orig_reset, orig_append = SileroVAD.maybe_reset, asd_patches.ASD.append_audio
        applied = asd_patches.apply(resample=False, crop=False)
        try:
            self.assertTrue(any(a.startswith("vad_reset") for a in applied))
            self.assertIs(SileroVAD.maybe_reset, asd_patches._maybe_reset_timeline)
            self.assertIs(asd_patches.ASD.append_audio, asd_patches._asd_append_audio_timeline)
        finally:
            asd_patches.revert()
        self.assertIs(SileroVAD.maybe_reset, orig_reset)
        self.assertIs(asd_patches.ASD.append_audio, orig_append)


if __name__ == '__main__':
    unittest.main()
