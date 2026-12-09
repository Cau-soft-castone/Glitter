"""lookahead_csv — 같은 트랙의 t+Δ 행 판정을 끼워 넣고, 없으면 직전 판정을 유지한다."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
from lookahead_csv import shift_rows


def row(t, track, on, conf, level=''):
    return {'timestamp': f'{t:.3f}', 'frame_idx': str(round(t * 10)), 'track_id': str(track),
            'bbox_x': '10', 'is_speaking': str(on), 'confidence': conf, 'speaking_level': level}


class LookaheadCsvTest(unittest.TestCase):
    def test_shifts_judgement_columns_per_track_and_keeps_others(self):
        rows = []
        for i in range(10):                      # 10fps, 트랙 1 은 0.5초부터 켜짐, 트랙 2 는 내내 꺼짐
            t = i / 10
            rows.append(row(t, 1, int(t >= 0.5), f'{t:.1f}', 'primary' if t >= 0.5 else ''))
            rows.append(row(t, 2, 0, '-1.0'))
        out = shift_rows(rows, 0.3)
        r1 = [r for r in out if r['track_id'] == '1']
        self.assertEqual([r['is_speaking'] for r in r1], ['0', '0', '1', '1', '1', '1', '1', '1', '1', '1'])  # 0.2초부터 켜짐
        self.assertEqual(r1[2]['confidence'], '0.5')                 # 0.2 행에 0.5 행의 점수
        self.assertEqual(r1[2]['speaking_level'], 'primary')
        self.assertEqual(r1[2]['bbox_x'], '10')                      # 다른 열은 그대로
        self.assertEqual(r1[2]['timestamp'], '0.200')
        self.assertTrue(all(r['is_speaking'] == '0' for r in out if r['track_id'] == '2'))   # 트랙 간 섞이지 않음
        self.assertEqual(r1[-1]['is_speaking'], '1')                 # 끝부분: 직전 판정 유지

    def test_gap_keeps_previous_judgement(self):
        rows = [row(0.0, 1, 1, '1.0'), row(0.1, 1, 1, '1.0'), row(1.5, 1, 0, '-2.0')]   # 0.1~1.5 미검출
        out = shift_rows(rows, 0.3)
        self.assertEqual(out[0]['is_speaking'], '1')                 # t+Δ=0.3 뒤 0.2초 안에 행 없음 → 직전(0.1) 유지
        self.assertEqual(out[2]['is_speaking'], '0')


if __name__ == '__main__':
    unittest.main()
