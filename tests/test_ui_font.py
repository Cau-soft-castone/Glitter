"""자막 글꼴 후보 탐색의 명시적 실패를 검증한다."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
try:
    from ui.caption_renderer import find_font_path
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False


@unittest.skipUnless(_PIL_AVAILABLE, 'Pillow 설치 환경에서 실행')
class FontFallbackTests(unittest.TestCase):
    def test_first_existing_candidate_is_selected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fallback.ttf'
            path.touch()
            self.assertEqual(find_font_path([Path(folder) / 'missing.ttf', path]), path)

    def test_no_candidate_has_clear_error(self):
        with self.assertRaisesRegex(FileNotFoundError, '글꼴'):
            find_font_path([Path('/definitely/missing/font.ttf')])


if __name__ == '__main__':
    unittest.main()
