"""장치/API 없이 공유 입력, 종료 배출, 시각 변환을 검증한다."""
import queue
import csv
import json
import tempfile
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline.live import AudioFanout, ASDWorker, SttSupervisor
from pipeline import Pipeline
from asd.pipeline_adapter import ASDAdapter
from collections import deque


class FakeSTT:
    def __init__(self):
        self.chunks = []

    def feed(self, chunk):
        self.chunks.append(chunk)


class LiveTests(unittest.TestCase):
    def test_worker_catches_up_audio_before_next_video(self):
        seen = []
        inbox = queue.Queue(160)
        class Adapter:
            def audio(self, pcm, timestamp):
                seen.append(timestamp)
                return []
            def video(self, frame, timestamp):
                # 느린 영상 분석 사이 도착한 음성을 모두 소비한 뒤여야 한다.
                self_count = len(seen)
                if self_count != 100:
                    raise RuntimeError(f'음성 지연: {self_count}/100')
                worker.stop_requested.set()
                return []
        for i in range(100):
            inbox.put(('audio', i * 0.03, bytes(960)))
        worker = ASDWorker(Adapter(), inbox, queue.Queue())
        worker.submit_video(3.0, None)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(worker.error)
        self.assertEqual(seen, [i * 0.03 for i in range(100)])
        self.assertTrue(inbox.empty())

    def test_shared_bytes_and_sample_clock(self):
        inbox, stt = queue.Queue(4), FakeSTT()
        fanout = AudioFanout(inbox, stt)
        first, second = bytes(960), bytes([1, 0])*480
        self.assertEqual(fanout.feed(first), 0)
        self.assertAlmostEqual(fanout.feed(second), 0.03)
        self.assertEqual(inbox.get(), ('audio', 0.0, first))
        self.assertEqual(inbox.get(), ('audio', 0.03, second))
        self.assertEqual(stt.chunks, [first, second])

    def test_backpressure_stops_without_silent_drop(self):
        inbox, stt = queue.Queue(1), FakeSTT()
        fanout = AudioFanout(inbox, stt)
        fanout.feed(bytes(960))
        with self.assertRaises(RuntimeError):
            fanout.feed(bytes(960))
        self.assertEqual(fanout.samples, 480)
        self.assertEqual(len(stt.chunks), 1)

    def test_stt_failure_keeps_asd_feed(self):
        inbox, stt = queue.Queue(4), FakeSTT()
        with patch.object(stt, 'feed', side_effect=RuntimeError('연결 끊김')):
            fanout = AudioFanout(inbox, stt)
            fanout.feed(bytes(960))
            fanout.feed(bytes(960))
        self.assertEqual(inbox.qsize(), 2)
        self.assertEqual(fanout.stt_error, '연결 끊김')

    def test_attach_stt_rebases_to_sample_clock_and_clears_error(self):
        class Rebasing(FakeSTT):
            def __init__(self):
                super().__init__()
                self.offset = None
            def rebase(self, offset):
                self.offset = offset
        inbox, broken = queue.Queue(8), FakeSTT()
        with patch.object(broken, 'feed', side_effect=RuntimeError('버퍼 초과')):
            fanout = AudioFanout(inbox, broken)
            fanout.feed(bytes(960))
            fanout.feed(bytes(960))
        fresh = Rebasing()
        fanout.attach_stt(fresh)
        fanout.feed(bytes(960))
        self.assertIsNone(fanout.stt_error)
        self.assertAlmostEqual(fresh.offset, 960 / 16000)     # 새 세션 자막 시각 = 지금까지 보낸 음성 길이 + 세션 안 시각
        self.assertEqual(len(fresh.chunks), 1)

    def test_supervisor_restarts_dead_stt_with_backoff(self):
        """STT 가 죽으면 delay 뒤 새 세션을 붙이고, 만들기가 실패하면 간격을 두 배로 늘려 계속 시도한다."""
        now = [100.0]
        logs = []
        made = []
        attempts = {'n': 0}
        def factory():
            attempts['n'] += 1
            if attempts['n'] == 1:
                raise RuntimeError('연결 시간 초과')
            client = FakeSTT()
            made.append(client)
            return client
        inbox, first = queue.Queue(16), FakeSTT()
        fanout = AudioFanout(inbox, first)
        supervisor = SttSupervisor(fanout, factory, first, delay=3, max_delay=10,
                                   clock=lambda: now[0], log=logs.append, threaded=False)
        self.assertIs(supervisor.step(), first)                  # 정상일 때는 그대로
        with patch.object(first, 'feed', side_effect=RuntimeError('음성 버퍼가 찼습니다')):
            fanout.feed(bytes(960))
        self.assertIsNone(supervisor.step())                    # 죽음을 알리고 3초 뒤로 예약
        self.assertIn('STT 중단', logs[-1])
        now[0] += 2.9
        self.assertIsNone(supervisor.step())                    # 아직
        self.assertEqual(attempts['n'], 0)
        now[0] += 0.2
        self.assertIsNone(supervisor.step())                    # 첫 시도 실패 → 6초 뒤
        self.assertEqual(supervisor.failures, 1)
        self.assertIn('재연결 실패', logs[-1])
        now[0] += 5.9
        self.assertIsNone(supervisor.step())
        now[0] += 0.2
        client = supervisor.step()                              # 성공 → fanout 에 붙음
        self.assertIs(client, made[0])
        self.assertIs(fanout.stt, made[0])
        self.assertIsNone(fanout.stt_error)
        self.assertEqual(supervisor.restarts, 1)
        self.assertIn('재연결', logs[-1])
        fanout.feed(bytes(960))
        self.assertEqual(len(made[0].chunks), 1)
        self.assertIs(supervisor.step(), made[0])               # 다시 정상
        # 다음 장애는 간격이 처음(3초)으로 돌아간다
        with patch.object(made[0], 'feed', side_effect=RuntimeError('다시 끊김')):
            fanout.feed(bytes(960))
        supervisor.step()
        self.assertIn('3초 뒤', logs[-1])

    def test_supervisor_connects_in_background_and_drops_late_result_after_stop(self):
        """연결은 실행 루프를 막지 않는 스레드에서. 종료 뒤 늦게 끝난 연결은 붙이지 않고 abort 한다."""
        import threading
        gate = threading.Event()
        class Slow(FakeSTT):
            def __init__(self):
                super().__init__()
                self.aborted = False
            def abort(self):
                self.aborted = True
        made = []
        def factory():
            gate.wait(2)
            client = Slow()
            made.append(client)
            return client
        inbox, first = queue.Queue(16), Slow()
        fanout = AudioFanout(inbox, first)
        supervisor = SttSupervisor(fanout, factory, first, delay=0, log=lambda m: None)
        with patch.object(first, 'feed', side_effect=RuntimeError('끊김')):
            fanout.feed(bytes(960))
        t = time.monotonic()
        self.assertIsNone(supervisor.step())        # 연결 스레드 시작, 바로 돌아온다
        self.assertIsNone(supervisor.step())
        self.assertLess(time.monotonic() - t, 0.5)
        supervisor.stop()
        gate.set()
        deadline = time.monotonic() + 2
        while supervisor._worker is not None and time.monotonic() < deadline:
            supervisor.step()
            time.sleep(0.01)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].aborted)            # 늦게 온 연결은 버림
        self.assertIsNone(fanout.stt)
        self.assertEqual(supervisor.restarts, 0)
        # 정상 흐름: stop 전이면 붙는다
        gate.clear()
        fanout2 = AudioFanout(queue.Queue(16), None)
        fanout2.stt_error = '끊김'
        sup2 = SttSupervisor(fanout2, factory, None, delay=0, log=lambda m: None)
        sup2.step()
        gate.set()
        deadline = time.monotonic() + 2
        while sup2.restarts == 0 and time.monotonic() < deadline:
            sup2.step()
            time.sleep(0.01)
        self.assertEqual(sup2.restarts, 1)
        self.assertIs(fanout2.stt, made[-1])

    def test_worker_drains_final_speaker_into_matcher(self):
        event = dict(t_start=0, t_end=1, track_id=0, score=0.9, bbox=(0,0,100,100))
        class Adapter:
            def audio(self, pcm, timestamp):
                return []
            def finish(self):
                return [event]
        inbox, outbox = queue.Queue(4), queue.Queue(4)
        inbox.put(('audio', 0, bytes(960)))
        inbox.put(None)
        worker = ASDWorker(Adapter(), inbox, outbox)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(worker.error)
        pipeline = Pipeline()
        pipeline.push_speaker(outbox.get_nowait())
        pipeline.push_caption(dict(t_start=0, t_end=1, text='발언'), received_at=2)
        self.assertEqual(pipeline.snapshot(2)['captions'], [{'text': '발언', 'color': None, 'overlap_colors': []}])
        self.assertEqual(pipeline._history[-1], event)

    def test_adapter_uses_source_time_not_processing_time(self):
        adapter = ASDAdapter.__new__(ASDAdapter)
        adapter.origin = 500
        adapter.audio_end = adapter.video_end = 1
        adapter.emitted_end = 0
        adapter.settings = dict(eval_interval=0.3, min_window=0.3,
                                eval_window=1.5, face_max_age=0.5, min_face_px=64)
        adapter.boxes = {7: ((1,2,100,100), 1)}
        adapter.speech = deque([(0,1)])
        adapter.detector = object()
        result = {7: (np.array([500.4,500.44]), np.array([0.9,0.8]), np.array([True,True]))}
        with patch('asd.pipeline_adapter.asd_patches.evaluate_frames', return_value=result):
            events = adapter._evaluate()
            self.assertAlmostEqual(events[0]['t_start'], 0.4)
            self.assertAlmostEqual(events[0]['t_end'], 0.44)
            self.assertEqual(events[0]['track_id'], 7)
            self.assertEqual(adapter._evaluate(), [])

    def test_worker_exposes_failure(self):
        class Adapter:
            def video(self, frame, timestamp):
                raise RuntimeError('검출 실패')
        inbox = queue.Queue(2)
        inbox.put(('video', 0, None))
        worker = ASDWorker(Adapter(), inbox, queue.Queue(2))
        worker.start()
        worker.join(2)
        self.assertEqual(worker.error, '검출 실패')

    def test_worker_finish_discards_video_backlog_but_processes_audio(self):
        seen = []
        class Adapter:
            def audio(self, pcm, timestamp):
                seen.append(('audio', timestamp))
                return []
            def video(self, frame, timestamp):
                seen.append(('video', timestamp))
                return []
            def finish(self):
                seen.append(('finish',))
                return []
        inbox, outbox = queue.Queue(8), queue.Queue(8)
        inbox.put(('video', 1.0, None))
        inbox.put(('audio', 1.0, bytes(960)))
        inbox.put(('video', 1.1, None))
        worker = ASDWorker(Adapter(), inbox, outbox)
        worker.request_finish()
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(worker.error)
        self.assertEqual(seen, [('audio', 1.0), ('finish',)])
        self.assertTrue(inbox.empty())

class CommandTests(unittest.TestCase):
    def test_origin_follows_warmup_and_first_audio_starts_at_zero(self):
        import importlib.util
        import contextlib
        import io
        import time
        import types
        from unittest.mock import Mock
        spec = importlib.util.spec_from_file_location('clock_command_test',
            Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py')
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)
        moments, audio_times = {}, []
        reads = []
        def read(frames, **kwargs):
            time.sleep(frames/16000)
            reads.append(time.perf_counter())
            return bytes(frames*2)
        mic = Mock()
        mic.start_stream.side_effect = lambda: time.sleep(.15)
        mic.read.side_effect = read
        pa = Mock()
        pa.get_device_count.return_value = 1
        pa.get_device_info_by_index.return_value = dict(index=0, name='MacBook', maxInputChannels=1)
        pa.get_default_input_device_info.return_value = pa.get_device_info_by_index.return_value
        pa.open.return_value = mic
        camera = Mock()
        def frame():
            time.sleep(.01)
            return True, np.zeros((10, 10, 3), dtype=np.uint8)
        camera.read.side_effect = frame
        adapter = Mock(last_faces=[])
        adapter.set_origin.side_effect = lambda origin: moments.update(origin=origin)
        adapter.video.return_value = []
        adapter.finish.return_value = []
        def audio(pcm, timestamp):
            audio_times.append(timestamp)
            return []
        adapter.audio.side_effect = audio
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(command, 'ASDAdapter', return_value=adapter), \
             patch.object(command.cv2, 'VideoCapture', return_value=camera), \
             patch.dict(sys.modules, {'pyaudio': types.SimpleNamespace(PyAudio=lambda: pa, paInt16=8)}), \
             patch.object(sys, 'argv', ['run_pipeline.py', '--duration', '.15', '--no-stt', '--outdir', folder]), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(), 0)
        self.assertGreaterEqual(moments['origin'], reads[0])
        self.assertLess(moments['origin'] - reads[0], .03)
        self.assertEqual(audio_times[0], 0)
        self.assertEqual(len(audio_times), len(reads)-1)

    def test_microphone_number_name_default_and_missing(self):
        import importlib.util
        from unittest.mock import Mock
        spec = importlib.util.spec_from_file_location('device_command_test',
            Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py')
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)
        devices = [dict(index=0, name='출력', maxInputChannels=0),
                   dict(index=1, name='MacBook Air 마이크', maxInputChannels=1),
                   dict(index=2, name='MacBook 외부', maxInputChannels=1)]
        pa = Mock()
        pa.get_device_count.return_value = len(devices)
        pa.get_device_info_by_index.side_effect = devices.__getitem__
        pa.get_default_input_device_info.return_value = devices[1]
        for selector in (None, '1', 'macbook'):
            self.assertEqual(command.select_microphone(pa, selector), devices[1])
        self.assertEqual(command.select_microphone(pa, '2'), devices[2])
        with self.assertRaisesRegex(RuntimeError, 'MacBook Air'):
            command.select_microphone(pa, '없는 장치')

    def test_full_command_with_fake_devices_and_stt(self):
        import importlib.util
        import contextlib
        import io
        import time
        import types
        path = Path(__file__).resolve().parents[1] / 'scripts/run_pipeline.py'
        spec = importlib.util.spec_from_file_location('pipeline_command_test', path)
        command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(command)
        chunks = []
        class Mic:
            def start_stream(self): pass
            def stop_stream(self): pass
            def close(self): pass
            def read(self, frames, **kwargs):
                time.sleep(frames/16000)
                return bytes(frames*2)
        class PA:
            def get_device_count(self): return 1
            def get_device_info_by_index(self, i):
                return dict(index=0, name='MacBook 테스트', maxInputChannels=1)
            def get_default_input_device_info(self): return self.get_device_info_by_index(0)
            def open(self, **kwargs): return Mic()
            def terminate(self): pass
        class Camera:
            def isOpened(self): return True
            def set(self, *args): pass
            def release(self): pass
            def read(self):
                time.sleep(0.03)
                return True, np.zeros((10,10,3), dtype=np.uint8)
        class Adapter:
            last_faces = [{"track_id": 42, "bbox": (0, 0, 100, 100)}]
            def __init__(self, *args): pass
            def set_origin(self, origin): pass
            def video(self, frame, timestamp): return []
            def audio(self, pcm, timestamp):
                return [dict(t_start=timestamp, t_end=timestamp+len(pcm)/32000,
                             track_id=42, score=0.9, bbox=(0,0,100,100))]
            def finish(self): return []
        class Client:
            def __init__(self, **kwargs): pass
            def start(self): pass
            def feed(self, pcm): chunks.append(pcm)
            def poll(self): return []
            def finish(self): return [dict(t_start=0, t_end=0.06, text='마지막 발언')]
            def abort(self): pass
        output = io.StringIO()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(command, 'ASDAdapter', Adapter), patch.object(command, 'ClovaSTT', Client), \
             patch.object(command.cv2, 'VideoCapture', return_value=Camera()), \
             patch.dict(sys.modules, {'pyaudio': types.SimpleNamespace(PyAudio=PA, paInt16=8)}), \
             patch.object(sys, 'argv', ['run_pipeline.py', '--duration', '0.24', '--outdir', folder.name]), \
             contextlib.redirect_stdout(output):
            self.assertEqual(command.main(), 0)
        with Path(folder.name, 'session.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(rows)
        self.assertEqual(rows[0]['frame_idx'], '0')
        self.assertGreater(float(rows[0]['timestamp']), 1_000_000_000)
        captions = [json.loads(line) for line in Path(folder.name, 'session_captions.jsonl').read_text().splitlines()]
        self.assertEqual(captions[-1]['text'], '마지막 발언')
        self.assertTrue(Path(folder.name, 'session_fps.txt').exists())
        self.assertGreater(len(chunks), 0)
        self.assertIn('마지막 발언', output.getvalue())
        self.assertIn('#3BE8B0', output.getvalue())
        self.assertIn('track_id=42', output.getvalue())
        self.assertIn('"active": [{"track_id": 42', output.getvalue())

        # 실제 장치 오류는 여전히 원인을 보존하고 실행을 중단해야 한다.
        errors = io.StringIO()
        with patch.object(command, 'ASDAdapter', Adapter), patch.object(command, 'ClovaSTT', Client), \
             patch.object(command.cv2, 'VideoCapture', return_value=Camera()), \
             patch.dict(sys.modules, {'pyaudio': types.SimpleNamespace(PyAudio=PA, paInt16=8)}), \
             patch.object(sys, 'argv', ['run_pipeline.py', '--duration', '0.24', '--outdir', folder.name]), \
             patch.object(Mic, 'read', side_effect=[bytes(960), OSError('Microphone disconnected')]), \
             patch.object(Mic, 'stop_stream', side_effect=OSError('Stream not open')), \
             patch.object(Mic, 'close', side_effect=OSError('Stream not open')), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            self.assertEqual(command.main(), 1)
        self.assertIn('마이크 입력 실패: Microphone disconnected', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
