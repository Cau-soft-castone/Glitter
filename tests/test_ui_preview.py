"""PipelineRecorder 14열 CSV preview 변환을 검증한다."""
import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline.recorder import HEADER
from ui.preview import SpeakerTimeline, assign_caption_colors, color_for_position, load_faces_by_frame, state_at


class PreviewTests(unittest.TestCase):
    COLORS = ['#3BE8B0', '#FFB347', '#67B7FF', '#EF85FF', '#FFF176', '#FF7F91']
    @staticmethod
    def _row(timestamp, frame_index, track_id, x, is_speaking):
        return [timestamp, frame_index, track_id, x, 10, 30, 40, is_speaking, 0.9, 30, '', '', '', '']

    def test_reads_current_recorder_columns_and_keeps_all_faces(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preview.csv'
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADER)
                for track in range(6):
                    writer.writerow([0, 0, track, track * 10, 10, 30, 40, 1, 0.9, 30, '', '', '', ''])
            faces = load_faces_by_frame(path, 640, self.COLORS)
            self.assertEqual(len(faces[0]), 6)
            state = state_at(faces[0], 0.0)
            self.assertEqual(len(state['active']), 6)

    def test_single_speaker_caption_uses_csv_assigned_color(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preview.csv'
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADER)
                writer.writerow(self._row(1.0, 0, 1, 40, 1))
                writer.writerow(self._row(1.0, 0, 2, 400, 0))
                writer.writerow(self._row(1.1, 1, 1, 40, 1))
            speakers = SpeakerTimeline.from_csv(path, 640, self.COLORS)
            captions = assign_caption_colors(
                [{'t_start': 1.0, 't_end': 1.1, 'text': '한 명'}], speakers,
                min_coverage=0.6,
            )
        expected = color_for_position(55, 640, self.COLORS)
        self.assertEqual(captions[0]['color'], expected)
        state = state_at([], 1.1, captions)
        self.assertEqual(state['captions'], [{'text': '한 명', 'color': expected}])

    def test_simultaneous_sample_keeps_caption_neutral(self):
        speakers = SpeakerTimeline({
            1.0: {'#111111'},
            1.1: {'#111111', '#222222'},
        })
        captions = assign_caption_colors(
            [{'t_start': 1.0, 't_end': 1.1, 'text': '동시 발화'}], speakers,
            min_coverage=0.6,
        )
        self.assertIsNone(captions[0]['color'])

    def test_three_positions_use_distinct_pipeline_palette_colors(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preview.csv'
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADER)
                for track, x in enumerate((20, 300, 580)):
                    writer.writerow(self._row(1.0, 0, track, x, 1))
            faces = load_faces_by_frame(path, 640, self.COLORS)
        colors = [face['color'] for face in faces[0]]
        self.assertEqual(colors, [self.COLORS[0], self.COLORS[2], self.COLORS[5]])
        self.assertEqual(len(set(colors)), 3)

    def test_same_seat_keeps_color_across_frames_and_speaker_switches(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preview.csv'
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADER)
                writer.writerow(self._row(1.0, 0, 1, 20, 1))
                writer.writerow(self._row(1.1, 1, 2, 20, 1))
                writer.writerow(self._row(1.2, 2, 1, 20, 1))
            faces = load_faces_by_frame(path, 640, self.COLORS)
        self.assertEqual([faces[index][0]['color'] for index in (0, 1, 2)], [self.COLORS[0]] * 3)

    def test_caption_color_matches_active_face_state_color(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'preview.csv'
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADER)
                writer.writerow(self._row(1.0, 0, 1, 20, 1))
                writer.writerow(self._row(1.1, 1, 1, 20, 1))
            faces = load_faces_by_frame(path, 640, self.COLORS)
            speakers = SpeakerTimeline.from_csv(path, 640, self.COLORS)
            captions = assign_caption_colors(
                [{'t_start': 1.0, 't_end': 1.1, 'text': '같은 화자'}], speakers,
            )
        state = state_at(faces[0], 1.1, captions)
        self.assertEqual(captions[0]['color'], faces[0][0]['color'])
        self.assertEqual(state['active'][0]['color'], state['captions'][0]['color'])

    def test_empty_palette_is_rejected(self):
        with self.assertRaises(ValueError):
            color_for_position(10, 640, [])

    def test_insufficient_dominant_coverage_keeps_caption_neutral(self):
        speakers = SpeakerTimeline({
            1.0: {'#111111'},
            1.1: {'#111111'},
            1.2: {'#222222'},
            1.3: {'#222222'},
        })
        captions = assign_caption_colors(
            [{'t_start': 1.0, 't_end': 1.3, 'text': '교대 발화'}], speakers,
            min_coverage=0.6,
        )
        self.assertIsNone(captions[0]['color'])


if __name__ == '__main__':
    unittest.main()
