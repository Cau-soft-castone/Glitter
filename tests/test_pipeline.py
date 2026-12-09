"""입력 장치 없이 시간 매칭의 주요 실패 상황을 검증한다."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline import Pipeline
from pipeline.matcher import match_speaker, overlapping_tracks


def speaker(track, start, end, score=0.9):
    return dict(track_id=track, t_start=start, t_end=end, score=score, bbox=(0, 0, 10, 10))


class PipelineTests(unittest.TestCase):
    def light(self, p, track, start=0):
        return p.step(start + .12, speakers=[speaker(track, start+i*.04, start+(i+1)*.04)
                                             for i in range(3)])

    def test_unlit_tracks_do_not_consume_colors(self):
        p = Pipeline()
        p.step(.04, speakers=[speaker(i, 0, .04) for i in range(10)])
        self.assertTrue(all(p.color_for(i) is None for i in range(10)))
        self.light(p, 20, .1)
        self.assertEqual(p.color_for(20), p.settings['colors'][0])

    def test_expired_track_keeps_color_while_palette_remains(self):
        # 참가자별 고유 색(FR-06): 만료돼도 팔레트가 남아 있으면 색을 반납하지 않는다.
        p = Pipeline()
        self.light(p, 1)
        color = p.color_for(1)
        self.light(p, 2, 1)
        self.assertEqual(p.color_for(1), color)
        self.assertNotEqual(p.color_for(2), color)
        state = self.light(p, 1, 2)
        self.assertEqual(state['active'][0]['color'], color)

    def test_same_track_keeps_color_before_expiration(self):
        p = Pipeline()
        self.light(p, 1)
        color = p.color_for(1)
        p.step(.32, speakers=[speaker(1, .12+i*.04, .16+i*.04, score=-1)
                              for i in range(5)])
        self.assertEqual(p.color_for(1), color)
        state = self.light(p, 1, .32)
        self.assertEqual(state['active'][0]['color'], color)

    def test_many_expired_tracks_do_not_exhaust_palette(self):
        # 팔레트가 다 찬 뒤에는 만료된 트랙의 색을 회수해 새 트랙이 색 없이 남지 않는다.
        p = Pipeline()
        n = len(p.settings['colors'])
        for track in range(2 * n):
            state = self.light(p, track, track*1.0)
            self.assertEqual(len(state['active']), 1)
            self.assertIsNotNone(state['active'][0]['color'])
        self.assertEqual(state['active'][0]['color'], p.settings['colors'][(2*n-1) % n])

    def test_caption_reserves_color_until_expiration(self):
        p = Pipeline()
        self.light(p, 1)
        color = p.color_for(1)
        p.step(.2, captions=[dict(t_start=0, t_end=.12, text='첫 화자')])
        state = self.light(p, 2, 1)
        self.assertNotEqual(p.color_for(2), color)
        self.assertEqual(state['captions'][0]['color'], color)
        self.light(p, 3, 6)
        self.assertNotIn(p.color_for(3), (None, color, p.color_for(2)))

    def test_step_connects_modules_and_expires_without_input(self):
        p = Pipeline()
        state = p.step(2, speakers=[speaker(0, 0, 2)],
                       captions=[dict(t_start=0, t_end=2, text='연결 확인')])
        self.assertEqual(state['captions'], [{'text': '연결 확인', 'color': p.color_for(0), 'overlap_colors': []}])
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


    def test_overlap_tracks_merge_duplicates_and_clip_caption(self):
        caption = dict(t_start=1, t_end=3, text='겹침')
        events = ([speaker(0, 0, 4)] * 5 + [speaker(1, 0, 1.2)] * 5
                  + [speaker(1, 2.7, 4)] * 5 + [speaker(2, 0, 1)])
        self.assertEqual(overlapping_tracks(caption, events, score_threshold=.5,
                                          overlap_min_s=.49), [0, 1])
        self.assertEqual(overlapping_tracks(caption, events, score_threshold=.5,
                                          overlap_min_s=.6), [])

    def test_overlap_markers_order_by_position(self):
        p = Pipeline()
        self.light(p, 0)
        self.light(p, 1, .2)
        events = [dict(speaker(0, 1, 3), bbox=(200, 0, 10, 10)),
                  dict(speaker(1, 1, 3), bbox=(20, 0, 10, 10))]
        state = p.step(3, speakers=events, captions=[dict(t_start=1, t_end=3, text='함께')])
        self.assertEqual(state['captions'][0], dict(
            text='함께', color=None, overlap_colors=[p.color_for(1), p.color_for(0)]))

    def test_turn_overlap_has_single_color_without_markers(self):
        p = Pipeline()
        self.light(p, 0)
        self.light(p, 1, .2)
        state = p.step(4, speakers=[speaker(0, 1, 3), speaker(1, 2.7, 4)],
                       captions=[dict(t_start=1, t_end=4, text='교대')])
        self.assertEqual(state['captions'][0]['color'], p.color_for(1))
        self.assertEqual(state['captions'][0]['overlap_colors'], [])

    def test_overlap_with_unassigned_color_has_no_marker(self):
        p = Pipeline()
        self.light(p, 0)
        state = p.step(3, speakers=[speaker(0, 1, 3), speaker(1, 1, 3)],
                       captions=[dict(t_start=1, t_end=3, text='함께')])
        self.assertIsNone(p.color_for(1))
        self.assertEqual(state['captions'][0]['overlap_colors'], [])

    def test_expired_overlap_history_has_no_markers(self):
        p = Pipeline()
        self.light(p, 0)
        self.light(p, 1, .2)
        state = p.step(40, speakers=[speaker(0, 1, 3), speaker(1, 1, 3)],
                       captions=[dict(t_start=1, t_end=3, text='오래됨')])
        self.assertEqual(state['captions'][0], dict(text='오래됨', color=None, overlap_colors=[]))

    def match(self, events):
        return match_speaker(dict(t_start=0, t_end=10, text='테스트'), events,
                             score_threshold=0.5, overlap_min_s=0.5, tail_min_s=0.2, tail_gap_s=0.1)

    def test_delayed_caption_uses_history(self):
        p = Pipeline()
        self.light(p, 0)
        p.push_caption(dict(t_start=0, t_end=.12, text='첫 사람'), received_at=.2)
        p.push_speaker(speaker(1, 2, 4))
        self.assertEqual(p.snapshot(3)['captions'][0]['color'], p.settings['colors'][0])

    def test_simultaneous_is_neutral_but_turn_taking_is_not(self):
        self.assertIsNone(self.match([speaker(0, 0, 8), speaker(1, 7, 10)]))          # 1초 겹침 = 동시 발화
        # 교대: 자막 끝에 가장 가까운 화자가 그 자막의 화자다 (앞 사람의 커버리지가 더 커도)
        self.assertEqual(self.match([speaker(0, 0, 7), speaker(1, 7, 10)]), 1)
        self.assertEqual(self.match([speaker(0, 0, 9.6), speaker(1, 9.3, 10)]), 1)   # 0.3초 겹침은 교대 겹침

    def test_turn_taking_tail_needs_evidence_and_separation(self):
        self.assertIsNone(self.match([speaker(0, 0, 9), speaker(1, 9.9, 10)]))        # 뒷사람 0.1초 → 근거 부족
        self.assertIsNone(self.match([speaker(0, 0, 10), speaker(1, 9.6, 10)]))       # 둘 다 끝까지 → 구분 불가

    def test_single_candidate_uses_color_when_asd_is_intermittent(self):
        self.assertEqual(self.match([speaker(0, 0, 4)] * 10), 0)

    def test_duplicates_do_not_change_turn_taking_result(self):
        self.assertEqual(self.match([speaker(0, 0, 2)] * 10 + [speaker(1, 2, 4)] * 10), 1)
        self.assertIsNone(self.match([speaker(0, 0, 4)] * 10 + [speaker(1, 0, 4)] * 10))

    def test_low_confidence_is_neutral(self):
        self.assertIsNone(self.match([speaker(0, 0, 10, 0.1)]))
        self.assertEqual(self.match([speaker(0, 0, 5), speaker(1, 5, 10)]), 1)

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
        p.push_caption(dict(t_start=0, t_end=.12, text='먼저 온 자막'), received_at=.15)
        self.assertIsNone(p.snapshot(.15)['captions'][0]['color'])
        for i in range(3):
            p.push_speaker(speaker(0, i*.04, (i+1)*.04))
        self.assertIsNotNone(p.snapshot(.2)['captions'][0]['color'])


if __name__ == '__main__':
    unittest.main()
