"""run_pipeline --show 연결 지점을 장치·네트워크 없이 검증한다."""
import argparse
import contextlib
import io
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


class _Capture:
    def __init__(self):
        self.frames = [np.zeros((12, 16, 3), dtype=np.uint8)]

    def isOpened(self):
        return True

    def get(self, prop):
        return 10.0 if prop == 5 else 1.0

    def read(self):
        if self.frames:
            return True, self.frames.pop(0)
        return False, None

    def release(self):
        pass


class ShowIntegrationTests(unittest.TestCase):
    def test_file_show_initializes_before_render_and_copies_faces(self):
        import importlib.util

        path = Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py'
        spec = importlib.util.spec_from_file_location('pipeline_show_test', path)
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)

        frame_faces = [{'track_id': 7, 'bbox': (1.0, 2.0, 5.0, 6.0)}]

        class Adapter:
            def __init__(self, *_args):
                self.last_faces = []

            def video(self, _frame, _timestamp):
                self.last_faces = frame_faces
                return []

            def audio(self, _pcm, _timestamp):
                return []

            def finish(self):
                return []

        renderer = Mock()
        ui_module = types.SimpleNamespace(initialize=Mock(return_value=renderer))
        config = {
            'live': {'audio_chunk_ms': 30},
            'asd': {},
            'pipeline': {},
            'ui': {},
        }
        args = argparse.Namespace(
            show=True, no_stt=True, duration=None, outdir='', tag='show-test',
        )
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(command, 'ASDAdapter', Adapter), \
             patch.object(command, 'PipelineRecorder') as recorder, \
             patch.object(command, 'extract_audio', return_value=b''), \
             patch.object(command.cv2, 'VideoCapture', return_value=_Capture()), \
             patch.dict(sys.modules, {'ui': ui_module}), \
             patch.object(command.cv2, 'imshow'), \
             patch.object(command.cv2, 'waitKey', return_value=27), \
             patch.object(command.cv2, 'destroyAllWindows'):
            args.outdir = folder
            result = command.run_file(Path('sample.mp4'), args, config)
        self.assertEqual(result, 0)
        ui_module.initialize.assert_called_once_with(config)
        renderer.render.assert_called_once()
        self.assertEqual(renderer.render.call_args.args[2], frame_faces)
        self.assertIsNot(renderer.render.call_args.args[2], frame_faces)

    def test_webcam_show_renders_with_copied_face_snapshot(self):
        import importlib.util

        path = Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py'
        spec = importlib.util.spec_from_file_location('pipeline_webcam_show_test', path)
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)

        frame_faces = [{'track_id': 9, 'bbox': (2.0, 1.0, 6.0, 8.0)}]

        class Adapter:
            instance = None

            def __init__(self, *_args):
                self.last_faces = []
                Adapter.instance = self

            def set_origin(self, _origin):
                pass

        class Worker:
            instance = None

            def __init__(self, adapter, _inbox, _outbox):
                self.adapter = adapter
                self.error = None
                self.processed = {'video': 0}
                self.stop_requested = threading.Event()
                self._alive = False
                self.submitted_frame = None
                Worker.instance = self

            def start(self):
                self._alive = True

            def submit_video(self, _timestamp, _frame):
                self.submitted_frame = _frame
                self.adapter.last_faces = frame_faces
                self.processed['video'] += 1
                return False

            def request_finish(self):
                self._alive = False

            def is_alive(self):
                return self._alive

            def join(self, timeout=None):
                pass

        class Camera:
            def isOpened(self):
                return True

            def set(self, *_args):
                pass

            def read(self):
                return True, np.zeros((12, 16, 3), dtype=np.uint8)

            def release(self):
                pass

        class Microphone:
            def start_stream(self):
                pass

            def stop_stream(self):
                pass

            def close(self):
                pass

            def read(self, frames, **_kwargs):
                time.sleep(0.001)
                return bytes(frames * 2)

        class PyAudio:
            def get_device_count(self): return 1
            def get_device_info_by_index(self, i):
                return dict(index=0, name='MacBook 테스트', maxInputChannels=1)
            def get_default_input_device_info(self): return self.get_device_info_by_index(0)
            def open(self, **_kwargs):
                return Microphone()

            def terminate(self):
                pass

        renderer = Mock()
        renderer.render.side_effect = lambda frame, _state, _faces: frame.fill(255)
        ui_module = types.SimpleNamespace(initialize=Mock(return_value=renderer))
        pyaudio_module = types.SimpleNamespace(PyAudio=PyAudio, paInt16=8)
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(command, 'ASDAdapter', Adapter), \
             patch.object(command, 'ASDWorker', Worker), \
             patch.object(command.cv2, 'VideoCapture', return_value=Camera()), \
             patch.dict(sys.modules, {'ui': ui_module, 'pyaudio': pyaudio_module}), \
             patch.object(command.cv2, 'imshow'), \
             patch.object(command.cv2, 'waitKey', return_value=ord('q')), \
             patch.object(command.cv2, 'destroyAllWindows') as destroy, \
             patch.object(sys, 'argv', ['run_pipeline.py', '--duration', '1', '--show', '--no-stt', '--outdir', folder]), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = command.main()

        self.assertEqual(result, 0, output.getvalue())
        ui_module.initialize.assert_called_once()
        renderer.render.assert_called_once()
        rendered_faces = renderer.render.call_args.args[2]
        self.assertEqual(rendered_faces, Adapter.instance.last_faces)
        self.assertIsNot(rendered_faces, Adapter.instance.last_faces)
        self.assertFalse(np.any(Worker.instance.submitted_frame))
        destroy.assert_called_once_with()

    def test_without_show_does_not_import_or_initialize_ui(self):
        import importlib.util

        sys.modules.pop('ui', None)
        path = Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py'
        spec = importlib.util.spec_from_file_location('pipeline_no_show_test', path)
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)
        self.assertNotIn('ui', sys.modules)


if __name__ == '__main__':
    unittest.main()
