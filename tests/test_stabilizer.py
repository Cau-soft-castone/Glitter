"""점등·소등 연속 판정과 현재 표시/과거 자막의 분리를 검증한다."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline import Pipeline
from pipeline.stabilizer import SpeakerStabilizer


def frame(index, track=0, score=0.9):
    return dict(track_id=track, t_start=index * .04, t_end=(index+1) * .04,
                score=score, bbox=(index, 10, 100, 120))


class StabilizerTests(unittest.TestCase):
    def setUp(self):
        self.pipeline = Pipeline()

    def feed(self, indices, track=0, score=.9):
        for index in indices:
            self.pipeline.push_speaker(frame(index, track, score))

    def active(self, now):
        return self.pipeline.snapshot(now)['active']

    def test_on_requires_distinct_frames_not_snapshot_calls(self):
        self.feed(range(2))
        for _ in range(10):
            self.assertEqual(self.active(.08), [])
            self.pipeline.push_speaker(frame(1))
        self.feed([2])
        active = self.active(.12)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['bbox'], (2, 10, 100, 120))
        self.assertEqual(active[0]['color'], self.pipeline.color_for(0))

    def test_off_requires_continuous_low_scores(self):
        self.feed(range(3))
        self.feed(range(3, 7), score=-1)
        self.assertEqual(len(self.active(.28)), 1)
        self.feed([7], score=2)
        self.feed(range(8, 12), score=-1)
        self.assertEqual(len(self.active(.48)), 1)
        self.feed([12], score=-1)
        self.assertEqual(self.active(.52), [])

    def test_middle_band_holds_state_but_resets_count(self):
        self.feed(range(2))
        self.feed([2], score=.2)
        self.feed([3])
        self.assertEqual(self.active(.16), [])
        self.feed([4, 5])
        self.feed([6], score=.2)
        self.assertEqual(len(self.active(.28)), 1)

    def test_missing_frames_break_consecutive_on_and_hold(self):
        self.feed([0, 1, 10])
        self.assertEqual(self.active(.44), [])
        self.feed([11, 12])
        self.assertEqual(len(self.active(.52)), 1)
        self.feed([20])
        self.assertEqual(self.active(.84), [])

    def test_silence_expires_and_late_result_cannot_relight(self):
        self.feed(range(3))
        self.assertEqual(len(self.active(.12)), 1)
        self.assertEqual(self.active(1), [])
        self.feed(range(3, 6))
        self.assertEqual(self.active(2), [])
        # 색을 회수한 뒤 도착한 과거 자막은 새 화자의 색을 추측하지 않는다.
        self.pipeline.push_caption(dict(t_start=0, t_end=.24, text='지난 발언'), received_at=2)
        self.assertIsNone(self.pipeline.snapshot(2)['captions'][0]['color'])

    def test_two_speakers_active_but_overlap_caption_neutral(self):
        for track in (0, 1):
            self.feed(range(3), track=track)
        self.pipeline.push_caption(dict(t_start=0, t_end=.12, text='동시 발언'), received_at=.12)
        state = self.pipeline.snapshot(.12)
        self.assertEqual([x['track_id'] for x in state['active']], [0, 1])
        self.assertIsNone(state['captions'][0]['color'])

    def test_turn_taking_expires_previous_speaker(self):
        self.feed(range(3))
        self.feed(range(25, 28), track=1)
        self.assertEqual([x['track_id'] for x in self.active(1.12)], [1])

    def test_reverse_and_overlapping_frames_do_not_change_latest_box(self):
        self.feed([5, 6, 7])
        self.feed([0, 1, 2], score=-1)
        event = frame(7, score=-1)
        event['t_end'] = .34
        self.pipeline.push_speaker(event)
        self.assertEqual(self.active(.34)[0]['bbox'][0], 7)

    def test_stale_batched_results_and_invalid_boxes_never_display(self):
        self.feed(range(3))
        self.assertEqual(self.active(2), [])
        self.pipeline.push_speaker(dict(frame(50), bbox=(0, 0, 0, 10)))
        self.feed([51, 52])
        self.assertEqual(self.active(2.12), [])

    def test_palette_exhaustion_never_returns_null_active_color(self):
        for track in range(9):
            self.feed(range(3), track=track)
        active = self.active(.12)
        self.assertEqual(len(active), len(self.pipeline.settings['colors']))
        self.assertTrue(all(x['color'] for x in active))

    def test_bad_settings_fail_early(self):
        # 설정 파일에서는 임계값을 asd 절에서 읽지만, 안정화기 단위 테스트는
        # 표시 전용 객체에 완성된 값을 직접 넘긴다.
        settings = dict(self.pipeline._display.settings)
        for override in ({'on_frames': 0}, {'off_frames': 1.5}, {'on_frames': True},
                         {'off_threshold': 4}, {'stale_seconds': float('nan')},
                         {'max_gap_seconds': -1}, {'stale_seconds': .01}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                SpeakerStabilizer(dict(settings, **override))


if __name__ == '__main__':
    unittest.main()
