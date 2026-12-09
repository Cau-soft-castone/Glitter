"""prelabel.py 의 순수 함수 — VAD 확률열 → 구간, 구간 → 화자 추정, Audacity 행."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
import prelabel  # noqa: E402


PER = int(round(0.1 / prelabel.CHUNK_S))     # 글자 하나 = 청크 3개 = 0.096초 (정확히 0.1초가 아니다)


def probs(pattern):
    """'1' 은 말소리, '0' 은 무음. 한 글자가 청크 PER 개."""
    return np.array([1.0 if c == '1' else 0.0 for c in pattern for _ in range(PER)], dtype=np.float32)


def t(n_chars):
    """글자 n 개가 끝나는 시각(초)."""
    return n_chars * PER * prelabel.CHUNK_S


def rows(seat_on):
    """seat_on: {seat: [(t, on)]} → load_pred 형태의 행."""
    out = []
    for seat, items in seat_on.items():
        for t, on in items:
            out.append({'t': t, 'on': on, 'seat': seat})
    return out


class SegmentsTest(unittest.TestCase):
    def test_split_on_half_second_silence_and_merge_shorter_gaps(self):
        # 1.0s 말 / 0.3s 쉼 / 0.5s 말 / 0.6s 쉼 / 0.4s 말
        segs = prelabel.segments_from_probs(probs('1111111111' '000' '11111' '000000' '1111'))
        self.assertEqual(len(segs), 2)
        (s1, e1, short1), (s2, e2, short2) = segs
        self.assertAlmostEqual(s1, 0.0, delta=0.02)
        self.assertAlmostEqual(e1, t(18), delta=0.02)        # 0.3s 쉼은 이어 붙임 → 1.73초
        self.assertFalse(short1)
        self.assertAlmostEqual(s2, t(24), delta=0.02)
        self.assertAlmostEqual(e2, t(28), delta=0.02)
        self.assertFalse(short2)

    def test_shorter_than_min_speech_marked_short(self):
        segs = prelabel.segments_from_probs(probs('11' '0000000' '1111'))       # 0.2s, 0.4s
        self.assertEqual([short for _, _, short in segs], [True, False])


class GuessSpeakersTest(unittest.TestCase):
    def test_picks_seat_with_most_lit_frames_and_flags_overlap(self):
        dt = 1 / 30
        ts = [i * dt for i in range(60)]                      # 0~2s
        pred = rows({
            'A': [(t, t < 1.9) for t in ts],                  # 거의 내내 켜짐
            'B': [(t, 0.8 <= t < 1.9) for t in ts],           # 1.1s 켜짐 → 동시 발화 후보
            'C': [(t, t < 0.2) for t in ts],                  # 0.2s 만 → 후보 아님 (직전 발화 꼬리)
        })
        [(_, _, _, speakers, on_frames)] = prelabel.guess_speakers([(0.0, 2.0, False)], pred, overlap_min_s=0.5, frame_dt=dt)
        self.assertEqual(speakers, ['A', 'B'])
        self.assertGreater(on_frames['A'], on_frames['B'])
        self.assertGreater(on_frames['B'], on_frames['C'])

    def test_unknown_when_nobody_lit(self):
        pred = rows({'A': [(0.5, False)], 'B': [(0.5, False)]})
        [(_, _, _, speakers, on_frames)] = prelabel.guess_speakers([(0.0, 1.0, False)], pred, overlap_min_s=0.5, frame_dt=1 / 30)
        self.assertEqual(speakers, ['?'])
        self.assertEqual(on_frames, {})


class OutputTest(unittest.TestCase):
    def test_build_rows_backchannel_tag_and_sorted(self):
        guessed = [(5.0, 6.0, False, ['B', 'A'], {}), (1.0, 1.2, True, ['C'], {})]
        self.assertEqual(prelabel.build_rows(guessed),
                         [(1.0, 1.2, 'C/backchannel'), (5.0, 6.0, 'A'), (5.0, 6.0, 'B')])

    def test_write_audacity_format(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'x.pre.txt'
            prelabel.write_audacity([(1.234, 2.5, 'A'), (3.0, 3.25, '/laugh')], out)
            self.assertEqual(out.read_text(encoding='utf-8'), '1.23\t2.50\tA\n3.00\t3.25\t/laugh\n')


if __name__ == '__main__':
    unittest.main()
