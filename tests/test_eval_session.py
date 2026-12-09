"""eval_session.py — 변환기·오경보율·지연·mAP 배선을 합성 데이터로 검증한다 (docs/evaluation.md §3 결정 1·2)."""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
import eval_session as es  # noqa: E402

W, H = 1280, 720
FPS = 10.0
CONFIG = {
    'eval': {'boundary_tolerance_s': 0.2, 'utterance_gap_s': 0.5, 'min_speech_s': 0.3,
             'overlap_min_s': 0.3, 'latency_report': 'p90'},
    'asd': {'hold': 0.8, 'min_face_px': 64},
    'pipeline': {'display': {'on_frames': 3, 'off_frames': 5}},
    'live': {'camera_width': W, 'camera_height': H},
}
# 좌석 A(왼쪽)=track 3, B=track 1, C=track 2. 트랙 번호와 좌석 순서가 다르게 둔다.
BOXES = {3: (100, 200, 150, 150), 1: (560, 200, 150, 150), 2: (1000, 200, 150, 150)}
TRACK_OF = {'A': 3, 'B': 1, 'C': 2}


def write_pred(path, on_intervals, *, epoch=0.0, seconds=20.0, scores=None):
    """on_intervals: {seat: [(start, end), ...]} 구간에서 is_speaking=1. scores: {seat: [(start,end,score)]}."""
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['timestamp', 'frame_idx', 'track_id', 'bbox_x', 'bbox_y', 'bbox_w', 'bbox_h', 'is_speaking',
                    'confidence', 'fps', 'speaking_level', 'yaw', 'pitch', 'roll'])
        n = int(seconds * FPS)
        for i in range(n):
            t = i / FPS
            for seat, track in TRACK_OF.items():
                on = any(s <= t <= e for s, e in on_intervals.get(seat, []))
                score = ''
                if scores and seat in scores:
                    for s, e, v in scores[seat]:
                        if s <= t <= e:
                            score = f'{v:.4f}'
                elif on:
                    score = '1.0000'
                else:
                    score = '-2.0000'
                x, y, bw, bh = BOXES[track]
                w.writerow([f'{epoch + t:.3f}', i + 1, track, x, y, bw, bh, int(on), score, '15.0', '', '0', '0', '0'])


def write_labels(path, rows):
    es.write_label_csv([{'t_start': s, 't_end': e, 'speaker': sp, 'note': note} for s, e, sp, note in rows], path)


class EvalSessionTests(unittest.TestCase):
    def run_eval(self, on, labels, **kw):
        tmp = Path(tempfile.mkdtemp())
        pred, lab = tmp / 'x_3p_t1.csv', tmp / 'x_3p_t1.csv.labels.csv'
        write_pred(pred, on, **{k: v for k, v in kw.items() if k in ('epoch', 'scores')})
        write_labels(lab, labels)
        return es.evaluate(pred, lab, 'auto', CONFIG, width=W, height=H,
                           label_offset=kw.get('label_offset', 0.0))

    def test_perfect_prediction_gives_ap_1_no_false_alarm_zero_latency(self):
        labels = [(2.0, 5.0, 'A', ''), (6.0, 9.0, 'B', ''), (10.0, 13.0, 'C', '')]
        r = self.run_eval({'A': [(2.0, 5.0)], 'B': [(6.0, 9.0)], 'C': [(10.0, 13.0)]}, labels)
        m = r['metrics']
        self.assertAlmostEqual(m['ap'], 1.0, places=3)
        self.assertEqual(m['false_pairs'], 0)
        self.assertEqual(m['false_alarm'], 0.0)
        self.assertEqual(m['n_measured'], 3)
        self.assertAlmostEqual(m['latency_p90'], 0.0, places=6)
        self.assertEqual(m['n_missed'], 0)
        # 좌석 자동 생성: 왼쪽부터 A, B, C
        self.assertEqual(list(r['detection']), ['A', 'B', 'C'])
        for d in r['detection'].values():
            self.assertEqual(d['miss_rate'], 0.0)

    def test_false_alarm_counts_other_speaker_and_silence_but_not_boundary(self):
        # B 가 A 발화 중(3~4s) 켜짐 = 타인 발화 중 오경보 10프레임+1, 침묵(15~16s) 켜짐 = 침묵 오경보 11프레임
        # A 는 정답보다 0.15s 늦게 꺼짐 → 경계 유예 0.2s 안이라 세지 않는다
        labels = [(2.0, 5.0, 'A', '')]
        r = self.run_eval({'A': [(2.0, 5.15)], 'B': [(3.0, 4.0), (15.0, 16.0)]}, labels)
        m = r['metrics']
        self.assertEqual(m['false_while_other_speaking'], 11)
        self.assertEqual(m['false_while_silence'], 11)
        self.assertEqual(m['false_pairs'], 22)
        # A 켜진 프레임: 2.0~5.15 중 경계 ±0.2 밖 = 2.3~4.7 → 25프레임 (유예 안쪽은 분모에서도 제외)
        self.assertEqual(m['on_pairs'], 22 + 25)
        self.assertAlmostEqual(m['false_alarm'], 22 / 47, places=6)

    def test_false_alarm_excl_tail_removes_only_post_label_tail(self):
        # A 가 정답(2~5s)보다 1.5s 늦게 꺼짐 → 5.2~6.5 는 꼬리(2초 안). B 의 침묵 오경보(15~16s)는 꼬리가 아니다
        labels = [(2.0, 5.0, 'A', '')]
        cfg = {**CONFIG, 'eval': {**CONFIG['eval'], 'tail_grace_s': 2.0}}
        tmp = Path(tempfile.mkdtemp())
        pred, lab = tmp / 'x_3p_t1.csv', tmp / 'x_3p_t1.csv.labels.csv'
        write_pred(pred, {'A': [(2.0, 6.5)], 'B': [(15.0, 16.0)]})
        write_labels(lab, labels)
        m = es.evaluate(pred, lab, 'auto', cfg, width=W, height=H)['metrics']
        tail = m['false_tail']
        self.assertGreater(tail, 0)
        self.assertEqual(m['false_pairs'], tail + 11)            # 꼬리 + B 침묵 11프레임
        self.assertEqual(m['false_silence_excl_tail'], 11)
        self.assertEqual(m['false_other_excl_tail'], 0)
        self.assertEqual(m['on_pairs_excl_tail'], m['on_pairs'] - tail)
        self.assertAlmostEqual(m['false_alarm_excl_tail'], 11 / (m['on_pairs'] - tail), places=6)
        # 정의 기준 수치는 그대로
        self.assertAlmostEqual(m['false_alarm'], (tail + 11) / m['on_pairs'], places=6)

    def test_flicker_counts_short_on_segments_per_seat(self):
        # A: 3초 점등 1개 + 0.3초 점등 1개(깜빡임). B: 0.2초 점등 1개(깜빡임). C: 없음 → 깜빡임 2 / 점등 구간 3
        # 구간 길이는 첫 소등 프레임까지라 10fps 에서 0.1초씩 길다: 3.1 / 0.4 / 0.3 → p50 0.4
        labels = [(2.0, 5.0, 'A', '')]
        cfg = {**CONFIG, 'eval': {**CONFIG['eval'], 'flicker_max_s': 0.5}}
        tmp = Path(tempfile.mkdtemp())
        pred, lab = tmp / 'x_3p_t1.csv', tmp / 'x_3p_t1.csv.labels.csv'
        write_pred(pred, {'A': [(2.0, 5.0), (8.0, 8.3)], 'B': [(12.0, 12.2)]})
        write_labels(lab, labels)
        m = es.evaluate(pred, lab, 'auto', cfg, width=W, height=H)['metrics']
        self.assertEqual(m['on_segments'], 3)
        self.assertEqual(m['flicker_segments'], 2)
        self.assertEqual(m['flicker_max_s'], 0.5)
        self.assertAlmostEqual(m['on_segment_p50'], 0.4, places=6)

    def test_sidecar_falls_back_from_cut_csv_and_run_snapshot_sets_thresholds(self):
        # x_3p_t1_cut10.csv 를 평가해도 fps 와 실행 스냅샷은 원본 태그 x_3p_t1 의 것을 읽는다
        tmp = Path(tempfile.mkdtemp())
        pred, lab = tmp / 'x_3p_t1_cut10.csv', tmp / 'labels.csv'
        write_pred(pred, {'A': [(2.0, 5.0)]})
        write_labels(lab, [(2.0, 5.0, 'A', '')])
        (tmp / 'x_3p_t1_fps.txt').write_text('frames=100 mean=40.0 min=10.0 max=60.0 p50=41.5 p05=20.0\n')
        (tmp / 'x_3p_t1_run.json').write_text(json.dumps({'config': {'asd': {**CONFIG['asd'], 'off_thr': -0.5}}}))
        r = es.evaluate(pred, lab, 'auto', CONFIG, width=W, height=H)
        self.assertEqual(r['metrics']['fps_p50'], 41.5)
        self.assertEqual(r['config']['asd']['off_thr'], -0.5)
        self.assertTrue(r['config']['asd_source'].startswith('run snapshot'))
        # 스냅샷이 없으면 평가 시점 config 와 그 사실을 기록
        r2 = self.run_eval({'A': [(2.0, 5.0)]}, [(2.0, 5.0, 'A', '')])
        self.assertEqual(r2['config']['asd'], CONFIG['asd'])
        self.assertIn('run snapshot 없음', r2['config']['asd_source'])

    def test_latency_measures_first_on_and_marks_carried_and_missed(self):
        labels = [(2.0, 5.0, 'A', ''), (5.3, 8.0, 'A', ''), (10.0, 12.0, 'B', ''), (14.0, 16.0, 'C', '')]
        # A: 2.4s 에 켜져서 8s 까지 유지 → 첫 발화 지연 0.4, 둘째 발화는 hold(0.8) 안에 이어짐 → carried
        # B: 10.7 에 켜짐 → 0.7.  C: 끝까지 안 켜짐 → miss
        r = self.run_eval({'A': [(2.4, 8.0)], 'B': [(10.7, 12.0)]}, labels)
        m = r['metrics']
        self.assertEqual(m['n_utterances'], 4)
        self.assertEqual(m['n_measured'], 2)
        self.assertEqual(m['n_carried'], 1)
        self.assertEqual(m['n_missed'], 1)
        self.assertAlmostEqual(m['latency_p50'], 0.55, places=6)
        self.assertAlmostEqual(m['latency_p90'], 0.67, places=6)
        self.assertAlmostEqual(m['miss_rate_utterance'], 1 / 3, places=6)
        statuses = [u['status'] for u in r['per_utterance']]
        self.assertEqual(sorted(statuses), ['carried', 'miss', 'ok', 'ok'])
        self.assertEqual(m['n_lead'], 0)
        self.assertAlmostEqual(m['latency_incl_lead_p90'], 0.67, places=6)   # 선점등 없으면 기존 분포와 같다

    def test_lead_on_before_label_start_counts_as_negative_latency_not_carried(self):
        # A 첫 발화 2.0 시작인데 1.7 부터 켜짐(침묵 중 선점등) → lead −0.3. 둘째 발화 5.3 은 첫 발화(끝 5.0) 중 켜진 채 이어짐 → carried.
        # B 10.0 시작, 9.5 부터 켜짐 → lead −0.5 (직전 발화 없음). C 는 정상 측정 0.2.
        labels = [(2.0, 5.0, 'A', ''), (5.3, 8.0, 'A', ''), (10.0, 12.0, 'B', ''), (14.0, 16.0, 'C', '')]
        r = self.run_eval({'A': [(1.7, 8.0)], 'B': [(9.5, 12.0)], 'C': [(14.2, 16.0)]}, labels)
        m = r['metrics']
        self.assertEqual((m['n_measured'], m['n_lead'], m['n_carried'], m['n_missed']), (1, 2, 1, 0))
        self.assertAlmostEqual(m['latency_p90'], 0.2, places=6)              # 정의 기준 통계는 측정 발화만
        self.assertAlmostEqual(m['lead_p50'], 0.4, places=6)                 # 먼저 켜진 정도 (0.3, 0.5 의 중앙)
        self.assertAlmostEqual(m['latency_incl_lead_p50'], -0.3, places=6)   # [-0.5, -0.3, 0.2]
        self.assertAlmostEqual(m['latency_incl_lead_p90'], 0.1, places=6)
        by_status = {u['status']: u for u in r['per_utterance']}
        self.assertAlmostEqual(by_status['lead']['latency'], -0.3, places=3) if by_status['lead']['seat'] == 'A' else None

    def test_epoch_timestamps_and_label_offset(self):
        # CSV 는 epoch, 라벨은 녹화 파일 기준(세션보다 1.5s 늦게 시작) → offset +1.5
        labels = [(0.5, 3.5, 'A', '')]          # 세션 시각 2.0~5.0
        r = self.run_eval({'A': [(2.0, 5.0)]}, labels, epoch=1_793_000_000.0, label_offset=1.5)
        self.assertTrue(r['time_base']['csv_is_epoch'])
        self.assertEqual(r['metrics']['false_pairs'], 0)
        self.assertAlmostEqual(r['metrics']['latency_p90'], 0.0, places=6)
        self.assertAlmostEqual(r['metrics']['ap'], 1.0, places=3)

    def test_tag_rows_are_not_speech_and_report_on_rate(self):
        labels = [(2.0, 5.0, 'A', ''), (7.0, 9.0, '', 'laugh'), (12.0, 13.0, 'B', 'cough')]
        # 웃음 구간 7~9 에서 B 가 8~9 켜짐 → 태그 on_rate 11/21, 오경보(침묵) 11
        r = self.run_eval({'A': [(2.0, 5.0)], 'B': [(8.0, 9.0)]}, labels)
        self.assertEqual(r['counts']['labels_speech'], 1)
        self.assertEqual(r['counts']['labels_tagged'], 2)
        self.assertEqual(r['metrics']['false_while_silence'], 11)
        laugh = r['tag_on_rates']['laugh']
        self.assertEqual(laugh['frames'], 21)
        self.assertEqual(laugh['frames_on'], 11)
        self.assertIn('cough', r['tag_on_rates'])

    def test_ap_uses_confidence_ranking_not_display(self):
        # 표시는 전부 꺼져 있어도 점수 순위가 정답과 일치하면 AP 1.0, 거꾸로면 낮다
        labels = [(2.0, 5.0, 'A', '')]
        good = {'A': [(2.0, 5.0, 2.0), (0.0, 1.9, -2.0), (5.1, 20.0, -2.0)], 'B': [(0.0, 20.0, -2.0)], 'C': [(0.0, 20.0, -2.0)]}
        r = self.run_eval({}, labels, scores=good)
        self.assertAlmostEqual(r['metrics']['ap'], 1.0, places=3)
        bad = {'A': [(2.0, 5.0, -3.0), (0.0, 1.9, 1.0), (5.1, 20.0, 1.0)], 'B': [(0.0, 20.0, 1.0)], 'C': [(0.0, 20.0, 1.0)]}
        r = self.run_eval({}, labels, scores=bad)
        self.assertLess(r['metrics']['ap'], 0.2)

    def test_audacity_txt_is_parsed_and_converted(self):
        tmp = Path(tempfile.mkdtemp())
        txt = tmp / 'take.txt'
        txt.write_text('2.000000\t5.000000\tA\n7.000000\t9.000000\t/laugh\n12.000000\t13.000000\tb/cough\n'
                       '\\\t440.000000\t440.000000\n', encoding='utf-8')
        rows = es.load_labels(txt)
        self.assertEqual([(r['speaker'], r['note']) for r in rows], [('A', ''), ('', 'laugh'), ('B', 'cough')])
        pred = tmp / 'take_pred.csv'                        # 변환 CSV(take.csv)와 이름이 겹치지 않게
        write_pred(pred, {'A': [(2.0, 5.0)]})
        r = es.evaluate(pred, txt, 'auto', CONFIG, width=W, height=H, out_json=tmp / 'o.json')
        self.assertTrue((tmp / 'take.csv').exists())        # 변환된 4열 CSV
        self.assertTrue((tmp / 'take_seats.csv').exists())  # 자동 좌석
        self.assertEqual(r['metrics']['n_measured'], 1)

    def test_label_validation(self):
        tmp = Path(tempfile.mkdtemp())
        bad = tmp / 'bad.csv'
        write_labels(bad, [(5.0, 2.0, 'A', '')])
        with self.assertRaises(ValueError):
            es.load_labels(bad)
        write_labels(bad, [(1.0, 2.0, 'Z', '')])
        with self.assertRaises(ValueError):
            es.load_labels(bad)
        write_labels(bad, [(1.0, 2.0, 'D', '')])
        pred = tmp / 'p.csv'
        write_pred(pred, {})
        with self.assertRaises(ValueError):                 # 라벨 좌석 D 가 자동 좌석(A~C)에 없음
            es.evaluate(pred, bad, 'auto', CONFIG, width=W, height=H, out_json=tmp / 'o.json')

    def test_dedupe_keeps_one_row_per_frame_and_seat(self):
        rows = [
            {'frame_idx': 1, 'seat': 'A', 'on': False, 'score': 0.1, 'w': 10, 'h': 10},
            {'frame_idx': 1, 'seat': 'A', 'on': True, 'score': -1.0, 'w': 5, 'h': 5},
            {'frame_idx': 2, 'seat': 'A', 'on': False, 'score': None, 'w': 5, 'h': 5},
        ]
        out = es.dedupe_per_frame(rows)
        self.assertEqual(len(out), 2)
        self.assertTrue(next(r for r in out if r['frame_idx'] == 1)['on'])

    def test_result_json_has_reproducibility_fields(self):
        labels = [(2.0, 5.0, 'A', '')]
        r = self.run_eval({'A': [(2.0, 5.0)]}, labels)
        saved = json.loads(Path(r['out_json']).read_text(encoding='utf-8'))
        for key in ('video', 'n_persons', 'commit', 'labels_sha256', 'config', 'metrics', 'time_base'):
            self.assertIn(key, saved)
        self.assertEqual(saved['n_persons'], 3)


if __name__ == '__main__':
    unittest.main()
