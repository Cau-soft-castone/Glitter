"""DisplayState 우선순위와 다인 마스크 경계를 검증한다."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
try:
    import PIL  # noqa: F401
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False


@unittest.skipUnless(_PIL_AVAILABLE, 'Pillow 설치 환경에서 실행')
class RendererTests(unittest.TestCase):
    def setUp(self):
        import ui.renderer as module

        self.module = module
        self.config = {
            'ui': {
                'status_caption': True, 'max_people': 6, 'mask_fps': 15,
                'model_cache': '~/.cache/glitter-test',
            },
            'pipeline': {'max_captions': 2},
        }
        self.model_path = Path(tempfile.gettempdir()) / 'glitter-ui-test.onnx'
        self.model_path.touch()
        self.segmenter = type('Segmenter', (), {
            'segment': lambda _self, frame: np.full(frame.shape[:2], 255, dtype=np.uint8),
        })()
        self.patches = [
            patch.object(module.ModelCache, 'ensure', return_value=self.model_path),
            patch.object(module, 'PPHumanSegmenter', return_value=self.segmenter),
            patch.object(module, 'find_font_path', return_value=Path('/tmp/font.ttf')),
            patch.object(module, 'load_font_data', return_value=b'font-data'),
        ]
        for item in self.patches:
            item.start()
        self.renderer = module.UIRenderer(self.config)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.model_path.unlink(missing_ok=True)

    def test_explicit_captions_take_priority_and_preserve_none_color(self):
        with patch.object(self.module, 'draw_caption_panels') as draw:
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            self.renderer.render(
                frame,
                {
                    'active': [{'track_id': 1, 'bbox': (20, 20, 30, 40), 'color': '#3BE8B0'}],
                    'captions': [{'text': '원문 자막', 'color': None}],
                },
            )
            captions = draw.call_args.args[1]
            self.assertEqual(captions, [{'text': '원문 자막', 'color': None}])
            self.assertEqual(draw.call_args.kwargs['font_data'], b'font-data')
            self.assertEqual(draw.call_args.kwargs['max_captions'], 2)

    def test_empty_captions_use_status_fallback_and_off_disables_it(self):
        with patch.object(self.module, 'draw_caption_panels') as draw:
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            active = [
                {'track_id': i, 'bbox': (10 + i * 20, 20, 20, 30), 'color': '#3BE8B0'}
                for i in range(6)
            ]
            self.renderer.render(frame, {'active': active, 'captions': []})
            self.assertEqual(draw.call_args.args[1][0]['text'], '6명의 발화자가 동시에 발화 중입니다.')
            self.renderer.status_caption = False
            self.renderer.render(frame, {'active': active, 'captions': []})
            self.assertEqual(draw.call_args.args[1], [])

    def test_all_faces_define_split_boundaries_but_only_active_are_outlined(self):
        faces = [
            {'track_id': 1, 'bbox': (10, 20, 20, 30)},
            {'track_id': 2, 'bbox': (70, 20, 20, 30)},
            {'track_id': 3, 'bbox': (130, 20, 20, 30)},
        ]
        active = [
            {'track_id': 1, 'bbox': faces[0]['bbox'], 'color': '#3BE8B0'},
            {'track_id': 3, 'bbox': faces[2]['bbox'], 'color': '#FFB347'},
        ]
        calls = []
        with patch.object(self.module, 'draw_mask_outline', side_effect=lambda _f, mask, color, _s, **_kwargs: calls.append((mask.copy(), color))), \
             patch.object(self.module, 'draw_caption_panels'):
            frame = np.zeros((100, 180, 3), dtype=np.uint8)
            self.renderer.render(frame, {'active': active, 'captions': []}, faces)
        self.assertEqual([color for _mask, color in calls], ['#3BE8B0', '#FFB347'])
        self.assertTrue(all(not np.any(mask[:, 50:110]) for mask, _color in calls))

    def test_empty_active_is_not_held(self):
        with patch.object(self.module, 'draw_active_speakers') as draw, patch.object(self.module, 'draw_caption_panels'):
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            self.renderer.status_caption = False
            self.renderer.render(frame, {'active': [{'track_id': 1, 'bbox': (20, 20, 30, 40), 'color': '#3BE8B0'}]})
            self.renderer.render(frame, {'active': [], 'captions': []})
            self.assertEqual(draw.call_args.args[1], [])

    def test_status_caption_normalizes_pipeline_and_preview_color_aliases(self):
        colors = {
            '#3BE8B0': '초록색', '#55e7ac': '초록색',
            '#67B7FF': '파란색', '#6babff': '파란색',
            '#EF85FF': '보라색', '#c783ff': '보라색',
            '  #C783FF  ': '보라색', '#UNKNOWN': '색상',
        }
        for color, name in colors.items():
            with self.subTest(color=color), patch.object(self.module, 'draw_caption_panels') as draw:
                self.renderer.render(
                    np.zeros((120, 160, 3), dtype=np.uint8),
                    {'active': [{'track_id': 1, 'bbox': (20, 20, 30, 40), 'color': color}], 'captions': []},
                )
                self.assertIn(name, draw.call_args.args[1][0]['text'])


if __name__ == '__main__':
    unittest.main()
