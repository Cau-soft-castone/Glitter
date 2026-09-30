"""입력 장치 없이 시간 매칭의 주요 실패 상황을 검증한다."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline import Pipeline
from pipeline.matcher import match_speaker


def speaker(track, start, end, score=0.9):
    return dict(track_id=track, t_start=start, t_end=end, score=score, bbox=(0, 0, 10, 10))


class PipelineTests(unittest.TestCase):
    def test_step_connects_modules_and_expires_without_input(self):
        p = Pipeline()
        state = p.step(2, speakers=[speaker(0, 0, 2)],
                       captions=[dict(t_start=0, t_end=2, text='연결 확인')])
        self.assertEqual(state['captions'], [{'text': '연결 확인', 'color': p.color_for(0)}])
        self.assertEqual(p.step(2 + p.settings['caption_seconds'])['captions'], [])

    def test_step_late_asd_updates_existing_caption(self):
        p = Pipeline()
        state = p.step(2, captions=[dict(t_start=0, t_end=2, text='지연')])
        self.assertIsNone(state['captions'][0]['color'])
        state = p.step(3, speakers=[speaker(0, 0, 2)])
        self.assertEqual(state['captions'][0]['color'], p.color_for(0))

    def test_step_overlap_keeps_neutral_caption(self):
        p = Pipeline()
        state = p.step(2, speakers=[speaker(0, 0, 2), speaker(1, 0, 2)],
                       captions=[dict(t_start=0, t_end=2, text='동시 발화')])
        self.assertIsNone(state['captions'][0]['color'])

    def match(self, events):
        return match_speaker(dict(t_start=0, t_end=10, text='테스트'), events,
                             score_threshold=0.5, min_coverage=0.6)

    def test_delayed_caption_uses_history(self):
        p = Pipeline()
        p.push_speaker(speaker(0, 0, 2))
        p.push_speaker(speaker(1, 2, 4))
        p.push_caption(dict(t_start=0, t_end=2, text='첫 사람'), received_at=3)
        self.assertEqual(p.snapshot(3)['captions'][0]['color'], p.settings['colors'][0])

    def test_simultaneous_is_neutral_but_turn_taking_is_not(self):
        self.assertIsNone(self.match([speaker(0, 0, 8), speaker(1, 7, 10)]))
        self.assertEqual(self.match([speaker(0, 0, 7), speaker(1, 7, 10)]), 0)

    def test_single_candidate_uses_color_when_asd_is_intermittent(self):
        self.assertEqual(self.match([speaker(0, 0, 4)] * 10), 0)

    def test_duplicates_do_not_break_multi_speaker_tie(self):
        self.assertIsNone(self.match(
            [speaker(0, 0, 2)] * 10 + [speaker(1, 2, 4)] * 10
        ))

    def test_low_confidence_and_tie_are_neutral(self):
        self.assertIsNone(self.match([speaker(0, 0, 10, 0.1)]))
        self.assertIsNone(self.match([speaker(0, 0, 5), speaker(1, 5, 10)]))

    def test_expired_history_is_neutral_and_caption_expires(self):
        p = Pipeline()
        p.push_speaker(speaker(0, 0, 2))
        p.push_caption(dict(t_start=0, t_end=2, text='늦은 자막'), received_at=40)
        self.assertIsNone(p.snapshot(40)['captions'][0]['color'])
        self.assertEqual(p.snapshot(46)['captions'], [])

    def test_out_of_order_time_rejected(self):
        p = Pipeline()
        p.snapshot(5)
        with self.assertRaises(ValueError):
            p.snapshot(4)

    def test_late_asd_can_complete_match(self):
        p = Pipeline()
        p.push_caption(dict(t_start=0, t_end=2, text='먼저 온 자막'), received_at=3)
        self.assertIsNone(p.snapshot(3)['captions'][0]['color'])
        p.push_speaker(speaker(0, 0, 2))
        self.assertIsNotNone(p.snapshot(4)['captions'][0]['color'])


if __name__ == '__main__':
    unittest.main()
