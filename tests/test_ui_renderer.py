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

    def test_neutral_caption_stays_neutral_with_one_visible_speaker(self):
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

    def test_overlap_caption_stays_neutral_with_one_visible_speaker(self):
        caption = dict(text='함께', color=None, overlap_colors=['#3BE8B0', '#FFB347'])
        with patch.object(self.module, 'draw_caption_panels') as draw:
            self.renderer.render(np.zeros((120, 160, 3), dtype=np.uint8), {
                'active': [dict(track_id=1, bbox=(20, 20, 30, 40), color='#3BE8B0')],
                'captions': [caption]})
            self.assertEqual(draw.call_args.args[1], [caption])

    def test_dot_size_config(self):
        self.assertEqual(self.renderer.caption_style.dot_px, 10)
        self.config['ui']['caption_dot_px'] = 0
        self.assertEqual(self.module.validate_ui_config(self.config)['caption']['dot_px'], 0)
        for value in (-1, True, 1.5):
            self.config['ui']['caption_dot_px'] = value
            with self.assertRaises(ValueError):
                self.module.validate_ui_config(self.config)

    def test_multiple_visible_speakers_preserve_neutral_caption(self):
        with patch.object(self.module, 'draw_caption_panels') as draw:
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            active = [
                {'track_id': 1, 'bbox': (20, 20, 30, 40), 'color': '#3BE8B0'},
                {'track_id': 2, 'bbox': (80, 20, 30, 40), 'color': '#FFB347'},
            ]
            self.renderer.render(
                frame,
                {'active': active, 'captions': [{'text': '동시 발화', 'color': None}]},
            )
            self.assertEqual(draw.call_args.args[1], [{'text': '동시 발화', 'color': None}])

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

    def test_colored_caption_holds_matching_face_outline_until_caption_expires(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        face = {'track_id': 1, 'bbox': (20, 20, 30, 40)}
        active = {'track_id': 1, 'bbox': face['bbox'], 'color': '#3BE8B0'}
        colors = []
        with patch.object(
            self.module,
            'draw_mask_outline',
            side_effect=lambda _frame, _mask, color, _style, **_kwargs: colors.append(color),
        ), patch.object(self.module, 'draw_caption_panels'):
            self.renderer.render(frame, {'active': [active], 'captions': []}, [face])
            colors.clear()
            self.renderer.render(
                frame,
                {'active': [], 'captions': [{'text': '원문 자막', 'color': '#3BE8B0'}]},
                [face],
            )
            self.assertEqual(colors, ['#3BE8B0'])

            colors.clear()
            self.renderer.render(frame, {'active': [], 'captions': []}, [face])
            self.assertEqual(colors, [])

    def test_new_speaker_releases_previous_caption_outline(self):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        faces = [
            {'track_id': 1, 'bbox': (20, 20, 30, 40)},
            {'track_id': 2, 'bbox': (80, 20, 30, 40)},
        ]
        first = {'track_id': 1, 'bbox': faces[0]['bbox'], 'color': '#3BE8B0'}
        second = {'track_id': 2, 'bbox': faces[1]['bbox'], 'color': '#FFB347'}
        colors = []
        with patch.object(
            self.module, 'draw_mask_outline',
            side_effect=lambda _frame, _mask, color, _style, **_kwargs: colors.append(color),
        ), patch.object(self.module, 'draw_caption_panels'):
            self.renderer.render(frame, {'active': [first], 'captions': []}, faces)
            colors.clear()
            self.renderer.render(
                frame,
                {'active': [second], 'captions': [{'text': '첫 발화', 'color': '#3BE8B0'}]},
                faces,
            )
            self.assertEqual(colors, ['#FFB347'])

            colors.clear()
            self.renderer.render(
                frame,
                {'active': [], 'captions': [
                    {'text': '첫 발화', 'color': '#3BE8B0'},
                    {'text': '둘째 발화', 'color': '#FFB347'},
                ]},
                faces,
            )
            self.assertEqual(colors, ['#FFB347'])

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



@unittest.skipUnless(_PIL_AVAILABLE, 'Pillow 설치 환경에서 실행')
class CaptionMarkerTests(unittest.TestCase):
    def render(self, colors=None, dot_px=10):
        from ui.caption_renderer import CaptionStyle, draw_caption_panels
        caption = dict(text='함께 말하는 자막', color=None)
        if colors is not None:
            caption['overlap_colors'] = colors
        return draw_caption_panels(np.zeros((480, 640, 3), dtype=np.uint8),
                                   [caption], style=CaptionStyle(dot_px=dot_px))

    def test_two_colored_dots_on_left_and_cache_separation(self):
        legacy = self.render()
        colors = ['#3BE8B0', '#FFB347']
        marked = self.render(colors)
        centers = []
        for color in colors:
            bgr = [int(color[i:i+2], 16) for i in (5, 3, 1)]
            ys, xs = np.where(np.all(marked == bgr, axis=2))
            self.assertGreater(len(xs), 20)
            self.assertLess(xs.max(), 320)
            centers.append(xs.mean())
        self.assertAlmostEqual(centers[1] - centers[0], 14)
        self.assertFalse(np.array_equal(legacy, marked))
        np.testing.assert_array_equal(legacy, self.render())
        reversed_dots = self.render(list(reversed(colors)))
        self.assertFalse(np.array_equal(marked, reversed_dots))

    def test_legacy_empty_single_and_disabled_markers_are_identical(self):
        legacy = self.render()
        for colors, size in (([], 10), (['#3BE8B0'], 10),
                             (['#3BE8B0', '#FFB347'], 0)):
            np.testing.assert_array_equal(legacy, self.render(colors, size))


if __name__ == '__main__':
    unittest.main()
