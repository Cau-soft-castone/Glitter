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

    def test_audio_chunks_are_whole_even_when_frame_boundaries_do_not_align(self):
        # 29.9fps 면 프레임당 535샘플이라 30ms(480샘플) 청크 뒤에 55샘플 조각이 남는다.
        # 조각을 VAD 에 넣으면 상태기가 깨지므로(11/3) 마지막 하나를 빼고는 전부 온전한 청크여야 한다.
        camera = Mock()
        camera.get.side_effect = lambda prop: 29.9 if prop == command.cv2.CAP_PROP_FPS else 30
        camera.read.return_value = (True, object())
        adapter = Mock(last_faces=[])
        adapter.audio.return_value = adapter.video.return_value = adapter.finish.return_value = []
        total = 32000 * 1 + 100            # 1초 + 50샘플: 끝에 조각 하나
        with tempfile.TemporaryDirectory() as folder:
            args = argparse.Namespace(show=False, duration=1.0, no_stt=True, outdir=folder, tag='chunks')
            with patch.object(command.cv2, 'VideoCapture', return_value=camera), \
                 patch.object(command, 'ASDAdapter', return_value=adapter), \
                 patch.object(command, 'extract_audio', return_value=bytes(total)), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(command.run_file(Path('sample.mp4'), args,
                    {'live': {'audio_chunk_ms': 30}, 'asd': {}}), 0)
        sizes = [len(c.args[0]) for c in adapter.audio.call_args_list]
        self.assertEqual(sum(sizes), 32000)                      # duration 으로 잘린 1초 전부 전달
        self.assertTrue(all(size == 960 for size in sizes[:-1]), sizes[:10])
        self.assertLessEqual(sizes[-1], 960)
        # 청크 시각은 바이트 오프셋 그대로 (잘라 넣지 않았으므로 단조 증가·연속)
        starts = [c.args[1] for c in adapter.audio.call_args_list]
        self.assertEqual(starts, sorted(starts))

    def test_poll_key_runs_wait_key_only_every_n_frames(self):
        with patch.object(command.cv2, 'waitKey', return_value=ord('q')) as wait:
            keys = [command.poll_key(i, 2) for i in range(6)]
        self.assertEqual(keys, [ord('q'), 255, ord('q'), 255, ord('q'), 255])
        self.assertEqual(wait.call_count, 3)
        with patch.object(command.cv2, 'waitKey', return_value=27) as wait:
            self.assertEqual([command.poll_key(i, 1) for i in range(3)], [27, 27, 27])
        self.assertEqual(wait.call_count, 3)

    def test_key_poll_every_validation(self):
        self.assertEqual(command.key_poll_every({}), 1)
        self.assertEqual(command.key_poll_every({'ui': {'key_poll_every': 3}}), 3)
        for bad in (0, -1, 1.5, True, '2'):
            with self.assertRaises(ValueError):
                command.key_poll_every({'ui': {'key_poll_every': bad}})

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
