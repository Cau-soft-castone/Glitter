import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline.recorder import HEADER, PipelineRecorder


class RecorderTests(unittest.TestCase):
    def test_writes_required_csv_columns_and_all_faces(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = PipelineRecorder(folder, 'sample')
            recorder.write_frame(1.23456, 7, [
                {'track_id': 0, 'bbox': (1, 2, 30, 40), 'head_pose': (1.2, -2.3, 3.4)},
                {'track_id': 1, 'bbox': (5, 6, 20, 10), 'head_pose': (None, None, None)},
            ], {'active': [{'track_id': 0, 'bbox': (1, 2, 30, 40), 'color': '#3BE8B0'}], 'captions': []},
                {0: 0.8}, 20.0)
            recorder.close()
            with Path(folder, 'sample.csv').open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(list(rows[0]), HEADER)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]['is_speaking'], '1')
            self.assertEqual(rows[1]['is_speaking'], '0')
            self.assertEqual(Path(folder, 'sample_fps.txt').read_text().split()[0], 'frames=1')

    def test_captions_are_jsonl_and_optional(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = PipelineRecorder(folder, 'sample')
            recorder.write_captions([{'t_start': 0.1, 't_end': 0.5, 'text': '안녕하세요'}])
            recorder.close()
            line = Path(folder, 'sample_captions.jsonl').read_text().splitlines()[0]
            self.assertEqual(json.loads(line)['text'], '안녕하세요')

        with tempfile.TemporaryDirectory() as folder:
            recorder = PipelineRecorder(folder, 'sample', write_captions=False)
            recorder.write_captions([{'t_start': 0, 't_end': 1, 'text': '저장하지 않음'}])
            recorder.close()
            self.assertFalse(Path(folder, 'sample_captions.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
