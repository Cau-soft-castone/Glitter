"""analyze_segments.py — 점등 구간·동시 점등·라벨 대조 분류를 합성 CSV 로 검증한다."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
import analyze_segments as az  # noqa: E402
import eval_session as es  # noqa: E402
from test_eval_session import W, H, FPS, write_pred, write_labels  # noqa: E402


class AnalyzeSegmentsTests(unittest.TestCase):
    def analyze(self, on, labels=None, captions=()):
        tmp = Path(tempfile.mkdtemp())
        pred = tmp / 'x_3p.csv'
        write_pred(pred, on)
        rows, _, _ = es.load_pred(pred)
        seats = es.auto_seats(rows, W, H)
        rows = es.dedupe_per_frame(es.assign_seats(rows, seats, W, H))
        lab = None
        if labels is not None:
            lab_path = tmp / 'labels.csv'
            write_labels(lab_path, labels)
            lab = es.load_labels(lab_path)
        return az.analyze(rows, list(captions), lab)

    def test_lit_runs_and_overlap_lengths(self):
        # A 2~5초, B 4.5~8초 → 겹침 0.5초(프레임 간격 0.1 포함하면 0.6) 한 구간
        r = self.analyze({'A': [(2, 5)], 'B': [(4.5, 8)]})
        self.assertEqual(r['lit']['A']['count'], 1)
        self.assertEqual(r['lit']['B']['count'], 1)
        self.assertEqual(r['overlap']['count'], 1)
        seg = r['overlap']['segments'][0]
        self.assertEqual(seg['pair'], 'A+B')
        self.assertAlmostEqual(seg['duration'], 0.6, places=1)
        self.assertEqual(r['overlap']['surviving_by_min_s']['0.5'], 1)
        self.assertEqual(r['overlap']['surviving_by_min_s']['0.3'], 1)

    def test_short_transition_overlap_drops_below_min(self):
        r = self.analyze({'A': [(2, 5)], 'B': [(4.9, 8)]})
        self.assertEqual(r['overlap']['count'], 1)
        self.assertEqual(r['overlap']['surviving_by_min_s']['0.5'], 0)
        self.assertEqual(r['overlap']['surviving_by_min_s']['0.1'], 1)

    def test_classification_against_labels_and_captions(self):
        on = {'A': [(2, 5)], 'B': [(6, 7)], 'C': [(10, 11), (15, 16)]}
        labels = [(2, 5, 'A', ''), (6, 7, 'A', ''), (12, 13, 'B', '')]
        captions = [(10, 11, '무색')]
        r = self.analyze(on, labels, captions)
        c = r['classified']
        self.assertEqual(c['정답 일치']['count'], 1)      # A 2~5
        self.assertEqual(c['타인 발화 중']['count'], 1)   # B 6~7 (라벨은 A)
        self.assertEqual(c['무색 자막']['count'], 1)      # C 10~11 (자막만 있음)
        self.assertEqual(c['자막 없음']['count'], 1)      # C 15~16
        kinds = {(s['seat'], s['t_start']): s['kind'] for s in r['segments']}
        self.assertEqual(kinds[('C', 15.0)], '자막 없음')
        # 라벨 공백 5초 이상: 7~12 (C 10~11 점등 1.1초 + B 6~7 의 마지막 프레임 꼬리 0.1초) 와 13~20 (C 15~16 점등 1.1초). 0~2 는 짧아서 제외
        gaps = c['silence_gaps']
        self.assertEqual([g['t_start'] for g in gaps], [7.0, 13.0])
        self.assertAlmostEqual(gaps[0]['lit_s'], 1.2, places=1)
        self.assertAlmostEqual(gaps[1]['lit_s'], 1.1, places=1)

    def test_no_labels_skips_classification(self):
        r = self.analyze({'A': [(1, 2)]})
        self.assertIsNone(r['classified'])
        self.assertEqual(r['overlap']['count'], 0)


if __name__ == '__main__':
    unittest.main()
