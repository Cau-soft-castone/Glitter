"""caption_latency.py — 도착 지연 정의·라벨 매칭·로그 추정을 합성 데이터로 검증한다 (experiments.md §16-3)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'eval'))
import caption_latency as cl  # noqa: E402


class MeasureTest(unittest.TestCase):
    def test_definitions(self):
        caps = [{'t_start': 1.0, 't_end': 3.0, 'text': 'a', 't_received': 4.2},
                {'t_start': 3.5, 't_end': 5.0, 'text': 'b', 't_received': 5.3}]
        r = cl.measure(caps, display_delay=1.0)
        self.assertEqual(r['n_measured'], 2)
        self.assertAlmostEqual(r['per_caption'][0]['d_end'], 1.2)
        self.assertAlmostEqual(r['per_caption'][0]['d_start'], 3.2)
        self.assertAlmostEqual(r['per_caption'][0]['on_screen'], 0.2)   # 1.2 − D
        self.assertAlmostEqual(r['per_caption'][1]['on_screen'], 0.0)   # 0.3 − D < 0 → 0
        self.assertAlmostEqual(r['d_end']['p50'], 0.75)
        self.assertAlmostEqual(r['d_end']['max'], 1.2)

    def test_label_match_and_bias(self):
        caps = [{'t_start': 1.0, 't_end': 2.7, 'text': 'a', 't_received': 3.7}]
        labels = [{'t_start': 0.9, 't_end': 3.0, 'speaker': 'A', 'note': ''},
                  {'t_start': 2.6, 't_end': 2.8, 'speaker': 'B', 'note': ''},   # 겹침 0.1 < A 의 1.7
                  {'t_start': 1.0, 't_end': 1.0, 'speaker': 'C', 'note': ''},   # 점 라벨은 제외
                  {'t_start': 1.0, 't_end': 2.7, 'speaker': '', 'note': 'laugh'}]  # 화자 없는 태그 제외
        r = cl.measure(caps, labels)
        row = r['per_caption'][0]
        self.assertEqual(row['label_speaker'], 'A')
        self.assertAlmostEqual(row['d_label'], 0.7)
        self.assertAlmostEqual(row['bias_end'], -0.3)
        self.assertEqual(r['n_unmatched'], 0)

    def test_missing_received_without_log_exits(self):
        with self.assertRaises(SystemExit):
            cl.attach_arrivals([{'t_start': 0, 't_end': 1, 'text': 'x'}], None)


class LogEstimateTest(unittest.TestCase):
    def test_midpoint_between_progress_lines(self):
        log = ('[진행] 1.0초 / 처리 영상 25\n'
               '[자막 수신] {"t_start": 0.2, "t_end": 0.9, "text": "a"}\n'
               '[진행] 2.0초 / 처리 영상 50\n'
               '[진행] 3.0초 / 처리 영상 75\n'
               '[자막 수신] {"t_start": 1.0, "t_end": 2.5, "text": "b"}\n')
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.log'
            p.write_text(log, encoding='utf-8')
            caps = [{'t_start': 0.2, 't_end': 0.9, 'text': 'a'}, {'t_start': 1.0, 't_end': 2.5, 'text': 'b'}]
            filled = cl.attach_arrivals(caps, p)
        self.assertEqual(filled, 2)
        self.assertAlmostEqual(caps[0]['t_received'], 1.5)   # (1.0 + 2.0) / 2
        self.assertAlmostEqual(caps[1]['t_received'], 3.0)   # 뒤 진행 줄 없음 → 앞 값
        self.assertTrue(caps[0]['estimated'])

    def test_main_writes_json(self):
        with tempfile.TemporaryDirectory() as d:
            caps = Path(d) / 't_captions.jsonl'
            caps.write_text(json.dumps({'t_start': 1.0, 't_end': 3.0, 'text': 'a', 't_received': 4.0}) + '\n', encoding='utf-8')
            cl.main(['--captions', str(caps), '--display-delay', '0'])
            out = json.loads((Path(d) / 't_caption_latency.json').read_text(encoding='utf-8'))
        self.assertEqual(out['n_measured'], 1)
        self.assertAlmostEqual(out['d_end']['p50'], 1.0)


if __name__ == '__main__':
    unittest.main()
