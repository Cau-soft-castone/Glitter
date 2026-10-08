"""파일 실행의 구간 제한과 장치 없는 사전 점검을 검증한다."""
import argparse
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PATH = Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py'
spec = importlib.util.spec_from_file_location('file_command', PATH)
command = importlib.util.module_from_spec(spec)
spec.loader.exec_module(command)


class FileExecutionTests(unittest.TestCase):
    def test_duration_limits_audio_for_asd_and_stt_including_final_drain(self):
        camera = Mock()
        camera.get.side_effect = lambda prop: 10 if prop == command.cv2.CAP_PROP_FPS else 20
        camera.read.return_value = (True, object())
        adapter = Mock(last_faces=[])
        adapter.audio.return_value = adapter.video.return_value = adapter.finish.return_value = []
        client = Mock()
        client.poll.return_value = client.finish.return_value = []
        with tempfile.TemporaryDirectory() as folder:
            args = argparse.Namespace(show=False, duration=0.25, no_stt=False, outdir=folder, tag='limited')
            with patch.object(command.cv2, 'VideoCapture', return_value=camera), \
                 patch.object(command, 'ASDAdapter', return_value=adapter), \
                 patch.object(command, 'ClovaSTT', return_value=client), \
                 patch.object(command, 'extract_audio', return_value=bytes(64000)), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(command.run_file(Path('sample.mp4'), args,
                    {'live': {'audio_chunk_ms': 30}, 'asd': {}}), 0)
            self.assertEqual(sum(len(c.args[0]) for c in adapter.audio.call_args_list), 8000)
            self.assertEqual(sum(len(c.args[0]) for c in client.feed.call_args_list), 8000)
            self.assertEqual(adapter.video.call_count, 3)
            for call in adapter.audio.call_args_list:
                self.assertLessEqual(call.args[1] + len(call.args[0]) / 32000, 0.25)
            client.finish.assert_called_once()
            camera.release.assert_called_once()

    def test_check_with_source_and_show_does_not_process_file_or_open_ui(self):
        with patch.object(command.sys, 'argv', ['run_pipeline.py', '--check', '--source', 'missing.mp4', '--show', '--no-stt']), \
             patch.object(command, 'ASDAdapter'), patch.object(command, 'run_file') as run_file, \
             patch.object(command.cv2, 'VideoCapture') as camera, \
             patch.dict(command.sys.modules, {'ui': Mock()}) as modules, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(), 0)
            run_file.assert_not_called()
            camera.assert_not_called()
            modules['ui'].initialize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
