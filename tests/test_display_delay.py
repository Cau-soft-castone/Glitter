"""표시 지연 버퍼 — 프레임은 지연 시계 이하 최신 하나, 이벤트는 t_end 가 지연 시계에 닿은 뒤에만."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline.delay import DisplayDelay
from pipeline import Pipeline


def speaker(t_start, t_end, track=1, score=1.0):
    return {'t_start': t_start, 't_end': t_end, 'track_id': track, 'score': score, 'bbox': (10, 10, 100, 100)}


class DisplayDelayTest(unittest.TestCase):
    def test_rejects_non_positive_delay(self):
        for bad in (0, -1, float('nan'), True):
            with self.assertRaises(ValueError):
                DisplayDelay(bad)

    def test_clock_is_now_minus_delay(self):
        self.assertAlmostEqual(DisplayDelay(1.5).clock(2.0), 0.5)
        self.assertLess(DisplayDelay(1.5).clock(1.0), 0)      # 아직 버퍼 채우는 중

    def test_frames_release_oldest_first_and_drop_only_when_backlogged(self):
        d = DisplayDelay(1.0, max_backlog=2)
        for ts in (0.0, 0.033, 0.066, 0.1, 0.133):
            d.push_frame(ts, f'f{ts}', faces=[{'track_id': 1}])
        frame, faces, _, _ = d.release(-0.5)
        self.assertIsNone(frame)                               # 아직 아무 프레임도 지연 시계에 안 닿음
        self.assertEqual(d.buffered_frames, 5)
        frame, faces, _, _ = d.release(0.07)                   # 닿은 것 3개(0, .033, .066) = backlog 한도 안
        self.assertEqual(frame, 'f0.0')                        # 가장 오래된 것부터
        self.assertEqual(faces, [{'track_id': 1}])
        self.assertEqual(d.dropped_frames, 0)
        frame, _, _, _ = d.release(0.07)
        self.assertEqual(frame, 'f0.033')                      # 다음 호출에 그다음 것
        frame, _, _, _ = d.release(0.2)                        # 닿은 것 3개(.066, .1, .133) → 한도 2+1 이내, 안 버림
        self.assertEqual(frame, 'f0.066')
        d.push_frame(0.166, 'f0.166'); d.push_frame(0.2, 'f0.2')
        frame, _, _, _ = d.release(0.3)                        # 닿은 것 4개 → 1개 버리고 그다음 것
        self.assertEqual(frame, 'f0.133')
        self.assertEqual(d.dropped_frames, 1)
        self.assertEqual(d.buffered_frames, 2)

    def test_events_held_until_t_end_reaches_clock_and_sorted(self):
        d = DisplayDelay(1.0)
        d.hold(speakers=[speaker(1.0, 1.04), speaker(0.96, 1.0), speaker(1.5, 1.54)],
               captions=[{'t_start': 0.0, 't_end': 1.2, 'text': '가'}])
        _, _, spk, cap = d.release(0.9)
        self.assertEqual((spk, cap), ([], []))
        _, _, spk, cap = d.release(1.04)
        self.assertEqual([e['t_end'] for e in spk], [1.0, 1.04])  # t_end 순
        self.assertEqual(cap, [])                              # 자막은 1.2 에 닿아야 풀림
        _, _, spk, cap = d.release(1.2)
        self.assertEqual(spk, [])
        self.assertEqual([c['text'] for c in cap], ['가'])
        self.assertEqual(d.pending_events, 1)                  # 1.54 짜리 하나 남음

    def test_pipeline_with_delayed_clock_lights_border_at_frame_time(self):
        """지연 시계로 step 하면 이벤트가 '그 시각' 에 반영돼 영상 기준 지연이 사라진다."""
        pipeline = Pipeline()
        on_frames = pipeline.settings['display']['on_frames']
        d = DisplayDelay(1.0)
        # 실제 시각 1.3~1.5 에 도착한 이벤트(발화 시각 0.9~1.1). 지연 없는 파이프라인이면 1.3 이후에야 켜진다.
        arrivals = [speaker(0.9 + i / 25, 0.9 + (i + 1) / 25, score=5.0) for i in range(on_frames + 2)]
        d.hold(speakers=arrivals)
        lit_at = None
        now = 1.3
        while now < 2.5 and lit_at is None:
            t = d.clock(now)
            _, _, spk, cap = d.release(t)
            state = pipeline.step(t, speakers=spk, captions=cap)
            if state['active']:
                lit_at = t
            now += 1 / 30
        self.assertIsNotNone(lit_at)
        # 켜지는 데 on_frames 개 연속 이벤트가 필요하므로 발화 시작 + on_frames/25 근처에서 켜진다.
        self.assertLess(lit_at, 0.9 + on_frames / 25 + 0.1)

    def test_lookahead_must_be_within_delay(self):
        for bad in (-0.1, 1.5, float('nan'), True):
            with self.assertRaises(ValueError):
                DisplayDelay(1.0, lookahead_s=bad)
        self.assertEqual(DisplayDelay(1.0).lookahead_s, 0)              # 기본 0 = 11/9 동작
        self.assertAlmostEqual(DisplayDelay(1.0, lookahead_s=1.0).judge_clock(0.2), 1.2)

    def test_lookahead_releases_speakers_early_but_not_captions(self):
        """Δ=0.5: 화자 이벤트는 t+Δ 까지, 자막은 t 까지만 풀린다. 프레임은 t 기준 그대로."""
        d = DisplayDelay(1.0, lookahead_s=0.5)
        d.push_frame(1.0, 'f1.0'); d.push_frame(1.4, 'f1.4')
        d.hold(speakers=[speaker(1.0, 1.04), speaker(1.46, 1.5), speaker(1.5, 1.54)],
               captions=[{'t_start': 0.5, 't_end': 1.3, 'text': '가'}])
        frame, _, spk, cap = d.release(1.0)
        self.assertEqual(frame, 'f1.0')                                 # 프레임은 지연 시계 t 이하 것
        self.assertEqual([e['t_end'] for e in spk], [1.04, 1.5])        # 1.5 <= 1.0 + 0.5 → 앞당겨 풀림
        self.assertEqual(cap, [])                                       # 자막 1.3 은 t=1.0 에 아직
        _, _, spk, cap = d.release(1.3)
        self.assertEqual(cap[0]['text'], '가')                          # 자막은 Δ 없이 t 기준
        self.assertEqual([e['t_end'] for e in spk], [1.54])             # 1.54 <= 1.3 + 0.5 → 이제 풀림
        self.assertEqual(d.pending_events, 0)

    def test_pipeline_with_lookahead_lights_border_earlier_on_frame_clock(self):
        """T+Δ 로 step 하면 같은 이벤트가 프레임 시계 기준 Δ 만큼 먼저 켜진다 (점수 지연 꼬리 보정)."""
        def lit_frame_clock(lookahead):
            pipeline = Pipeline()
            on_frames = pipeline.settings['display']['on_frames']
            d = DisplayDelay(1.0, lookahead_s=lookahead)
            d.hold(speakers=[speaker(0.9 + i / 25, 0.9 + (i + 1) / 25, score=5.0) for i in range(on_frames + 2)])
            now = 1.0
            while now < 3.0:
                t = d.clock(now)
                if t >= 0:
                    _, _, spk, cap = d.release(t)
                    state = pipeline.step(d.judge_clock(t), speakers=spk, captions=cap)
                    if state['active']:
                        return t, on_frames
                now += 1 / 30
            self.fail('점등되지 않음')
        base, on_frames = lit_frame_clock(0)
        early, _ = lit_frame_clock(0.5)
        self.assertAlmostEqual(base - early, 0.5, delta=1 / 30 + 1e-6)  # 프레임 시계 기준 Δ 만큼 먼저
        self.assertGreater(early, 0.9 + on_frames / 25 - 0.5 - 0.1)


if __name__ == '__main__':
    unittest.main()
