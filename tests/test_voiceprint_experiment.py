"""독립 runner의 causal 입력, 표시 보존, 장치 없는 점검과 종료 계약."""
import builtins
import contextlib
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('voiceprint_command', ROOT / 'scripts/run_voiceprint_experiment.py')
command = importlib.util.module_from_spec(spec)
spec.loader.exec_module(command)
from pipeline import Pipeline
from voiceprint import ExtractionJob, VoiceprintResult


def config():
    return yaml.safe_load((ROOT / 'config.yaml').read_text())


def stats():
    return {'frames': 0, 'video_replaced': 0, 'stop_reason': 'eof', 'error': None}


def event(start=0, end=0.04, track=1):
    return dict(t_start=start, t_end=end, track_id=track, score=1.5, bbox=(1., 2., 70., 70.))


def shadow_session():
    # runner 동작을 검증하므로 실제 모델·추론은 만들지 않는다.
    core = Mock(profiles=[{'candidate_id': 1, 'confirmed': True}], counters={'prepared': 2})
    worker = Mock(counters={'inferences': 2})
    worker.poll.return_value = []
    worker.wait_idle.return_value = worker.close.return_value = True
    cfg = SimpleNamespace(min_segment_s=1.5, independent_gap_s=0.2)
    with patch('voiceprint.VoiceprintConfig.from_mapping', return_value=cfg), \
         patch('voiceprint.VoiceprintCore', return_value=core), \
         patch('voiceprint.SherpaExtractor', return_value=Mock(available=True)), \
         patch('voiceprint.ShadowWorker', return_value=worker):
        session = command.ShadowSession(config()['voiceprint'], command.Metadata(3), deterministic=True)
    return session, core, worker


class RunnerTests(unittest.TestCase):
    def test_cli_defaults_and_invalid_values(self):
        self.assertEqual(command.parse_args([]).voiceprint, 'off')
        self.assertEqual(command.parse_args([]).duration, 30)
        for argv in (['--duration', 'nan'], ['--duration', '0'], ['--tag', '../escape']):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                command.parse_args(argv)

    def test_file_sync_override_preserves_product_config(self):
        cfg = config()
        cfg['asd']['async_eval'] = True
        self.assertFalse(command.effective_asd(command.parse_args(['--source', 'file.mp4']), cfg)['async_eval'])
        self.assertTrue(command.effective_asd(command.parse_args([]), cfg)['async_eval'])
        self.assertTrue(cfg['asd']['async_eval'])

    def test_off_check_never_imports_experiment_or_opens_devices(self):
        original = builtins.__import__
        def guarded(name, *args, **kwargs):
            if name.split('.')[0] in ('voiceprint', 'pyaudio', 'stt', 'ui'):
                raise AssertionError(f'금지된 import: {name}')
            return original(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=guarded), \
             patch.object(command, 'preflight', return_value={}), \
             patch.object(command, 'run_file') as run_file, \
             patch.object(cv2, 'VideoCapture') as camera, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(['--check', '--voiceprint', 'off', '--show']), 0)
        camera.assert_not_called()
        run_file.assert_not_called()

    def test_check_shadow_model_failure_nonzero_and_closed(self):
        with patch('voiceprint.SherpaExtractor', side_effect=RuntimeError('model broken')), \
             patch.object(command, 'preflight', return_value={}), \
             patch.object(cv2, 'VideoCapture') as camera, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(['--check', '--voiceprint', 'shadow']), 1)
        camera.assert_not_called()

    def test_worker_preserves_complete_batch_and_copies_it(self):
        out = queue.Queue()
        worker = command.make_worker(Mock(), queue.Queue(), out)
        batch = [event(track=1), event(track=2)]
        worker.emit(batch)
        batch[0]['track_id'] = 99
        received = command.drain_batches(out)
        self.assertEqual(len(received), 1)
        self.assertEqual([e['track_id'] for e in received[0]], [1, 2])

    def test_abstain_scan_waits_for_watermark_and_never_retries(self):
        session, core, worker = shadow_session()
        core.prepare.return_value = VoiceprintResult('abstain', reason='no_evidence')
        session.events([[event(end=1.49)]], 2.0)
        core.prepare.assert_not_called()
        session.events([[event(end=2.0), event(end=2.0, track=2)]], 2.0)
        self.assertEqual([round(c.args[0], 2) for c in core.prepare.call_args_list], [0, .2, .4])
        session.events([], 2.1)
        self.assertEqual(core.prepare.call_count, 3)
        self.assertEqual(len(core.push_events.call_args.args[0]), 2)
        self.assertGreater(session.summary()['scheduler']['unattempted_tail_seconds'], 0)
        worker.submit.assert_not_called()

    def test_submitted_window_skips_overlap_even_if_queue_rejects(self):
        session, core, worker = shadow_session()
        job = Mock(spec=ExtractionJob)
        session.job_type = type(job)
        core.prepare.return_value = job
        worker.submit.return_value = False
        session.events([[event(end=3.3)]], 3.3)
        self.assertEqual([round(c.args[0], 2) for c in core.prepare.call_args_list], [0, 1.7])
        self.assertEqual(worker.wait_idle.call_count, 2)

    def test_close_captures_summary_before_reset_and_drains_results(self):
        session, core, worker = shadow_session()
        worker.poll.return_value = [VoiceprintResult('candidate', reason='candidate_created')]
        def close(**kwargs):
            core.profiles.clear()
            core.counters.clear()
            worker.counters.clear()
            return True
        worker.close.side_effect = close
        session.close()
        session.close()
        self.assertEqual(session.summary()['core_counters'], {'prepared': 2})
        self.assertEqual(len(session.summary()['profiles']), 1)
        self.assertEqual(session.metadata.counts['candidate_created'], 1)
        worker.close.assert_called_once()

    def test_close_timeout_is_recorded(self):
        session, _, worker = shadow_session()
        worker.close.return_value = False
        session.close()
        self.assertIn('종료 시간 초과', session.summary()['error'])

    def test_metadata_is_bounded_and_drops_vectors(self):
        metadata = command.Metadata(2)
        result = Mock()
        result.to_dict.return_value = {'reason': 'test', 'pcm': b'private', 'embedding': [1, 2]}
        for _ in range(4):
            metadata.add(result)
        self.assertEqual(len(metadata.rows), 2)
        self.assertEqual(metadata.evicted, 2)
        self.assertEqual(metadata.counts['test'], 4)
        self.assertNotIn('pcm', metadata.rows[0])
        self.assertNotIn('embedding', metadata.rows[0])

    def test_off_shadow_file_share_pcm_and_identical_pipeline_display(self):
        displays = []
        for enabled in (False, True):
            cap = Mock()
            cap.get.return_value = 10.0
            cap.read.return_value = (True, np.zeros((16, 16, 3), dtype=np.uint8))
            adapter = Mock(last_faces=[{'track_id': 99, 'bbox': (9, 9, 9, 9)}])
            adapter.audio.return_value = adapter.finish.return_value = []
            adapter.video.side_effect = lambda frame, now: [event(now, now + .04)]
            owned = command.AdapterOwner(adapter)
            shadow = Mock() if enabled else None
            pipeline = Pipeline(ROOT / 'config.yaml')
            rendered = []
            def render(renderer, frame, state, faces, cv):
                rendered.append(deepcopy(state))
                return False
            args = command.parse_args(['--source', 'fake.mp4', '--duration', '.25'])
            counts = stats()
            with patch.object(cv2, 'VideoCapture', return_value=cap), \
                 patch.object(command, 'extract_audio', return_value=bytes(64000)), \
                 patch.object(command, 'render_frame', side_effect=render):
                command.run_file(args, config(), owned, pipeline, shadow, None, counts)
            self.assertEqual(counts['frames'], 3)
            self.assertEqual(counts['audio_samples'], 4000)
            self.assertEqual(sum(len(c.args[0]) for c in adapter.audio.call_args_list), 8000)
            self.assertTrue(all(c.args[1] + len(c.args[0]) / 32000 <= .25 for c in adapter.audio.call_args_list))
            cap.release.assert_called_once()
            owned.finish()
            adapter.finish.assert_called_once()
            if shadow:
                self.assertEqual(adapter.audio.call_args_list, shadow.audio.call_args_list)
                events = [e for c in shadow.events.call_args_list for batch in c.args[0] for e in batch]
                self.assertTrue(all(e['track_id'] == 1 for e in events))
            displays.append(rendered)
        self.assertEqual(displays[0], displays[1])

    def test_q_and_interrupt_do_not_feed_remaining_audio(self):
        for interrupted in (False, True):
            cap = Mock()
            cap.get.return_value = 10.0
            cap.read.side_effect = KeyboardInterrupt if interrupted else None
            cap.read.return_value = (True, object())
            adapter = Mock(last_faces=[])
            adapter.video.return_value = adapter.finish.return_value = []
            counts = stats()
            with patch.object(cv2, 'VideoCapture', return_value=cap), \
                 patch.object(command, 'extract_audio', return_value=bytes(64000)), \
                 patch.object(command, 'render_frame', return_value=True):
                command.run_file(command.parse_args(['--source', 'fake.mp4']), config(),
                                 command.AdapterOwner(adapter), Mock(), None, None, counts)
            adapter.audio.assert_not_called()
            adapter.finish.assert_called_once()
            cap.release.assert_called_once()

    def test_decode_failure_still_finishes_adapter(self):
        adapter = Mock()
        adapter.finish.return_value = []
        with patch.object(command, 'extract_audio', side_effect=RuntimeError('decode')), \
             self.assertRaisesRegex(RuntimeError, 'decode'):
            command.run_file(command.parse_args(['--source', 'bad.mp4']), config(),
                             command.AdapterOwner(adapter), Mock(), None, None, stats())
        adapter.finish.assert_called_once()

    def test_main_ui_failure_finishes_adapter_once(self):
        adapter = Mock()
        with patch.object(command, 'preflight', return_value={}), \
             patch('asd.pipeline_adapter.ASDAdapter', return_value=adapter), \
             patch.dict(sys.modules, {'ui': Mock(initialize=Mock(side_effect=RuntimeError('ui failure')))}), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(command.main(['--show']), 1)
        adapter.finish.assert_called_once()

    def test_main_result_write_error_returns_one_without_traceback(self):
        output = io.StringIO()
        adapter = Mock()
        with patch.object(command, 'preflight', return_value={}), \
             patch('asd.pipeline_adapter.ASDAdapter', return_value=adapter), \
             patch.object(command, 'run_file', side_effect=RuntimeError('actual ASD failure')), \
             patch.object(command, 'write_results', side_effect=PermissionError('read only')), \
             contextlib.redirect_stderr(output), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(['--source', 'fake.mp4']), 1)
        self.assertIn('actual ASD failure', output.getvalue())
        self.assertIn('결과 저장 실패', output.getvalue())
        self.assertNotIn('Traceback', output.getvalue())
        adapter.finish.assert_called_once()

    def test_summary_file_uses_preserved_snapshot(self):
        session, _, _ = shadow_session()
        session.close()
        with tempfile.TemporaryDirectory() as folder:
            args = command.parse_args(['--outdir', folder])
            command.write_results(args, {}, stats(), session.metadata, session)
            saved = json.loads((Path(folder) / 'voiceprint.summary.json').read_text())
        self.assertEqual(len(saved['voiceprint']['profiles']), 1)
        self.assertIsNone(saved['accuracy'])
        self.assertFalse(saved['labels_available'])

    def test_live_warmup_precedes_origin_and_cleanup_survives_collect_error(self):
        order = []
        mic = Mock()
        mic.start_stream.side_effect = lambda: order.append('start_stream')
        mic.read.side_effect = lambda *a, **k: order.append('warmup') or bytes(960)
        pa = Mock()
        pa.open.return_value = mic
        pa.get_device_count.return_value = 0
        pa.get_default_input_device_info.return_value = {'index': 0, 'name': 'fake'}
        cap = Mock()
        cap.read.return_value = (False, None)
        raw = Mock()
        raw.set_origin.side_effect = lambda origin: order.append('origin')
        worker = Mock(error=None, processed={'audio': 0, 'video': 0})
        worker.is_alive.return_value = False
        worker.start.side_effect = lambda: order.append('worker')
        reader = Mock()
        reader.is_alive.return_value = False
        pipeline = Mock()
        pipeline.step.side_effect = RuntimeError('collect failed')
        owned = command.AdapterOwner(raw)
        with patch.dict(sys.modules, {'pyaudio': Mock(PyAudio=Mock(return_value=pa))}), \
             patch.object(cv2, 'VideoCapture', return_value=cap), \
             patch.object(command, 'make_worker', return_value=worker), \
             patch.object(command.threading, 'Thread', return_value=reader), \
             self.assertRaisesRegex(RuntimeError, 'collect failed'):
            command.run_webcam(command.parse_args([]), config(), owned, pipeline, None, None, stats())
        self.assertEqual(order, ['start_stream', 'warmup', 'origin', 'worker'])
        mic.close.assert_called_once()
        pa.terminate.assert_called_once()
        cap.release.assert_called_once()
        reader.join.assert_called()
        worker.request_finish.assert_called_once()

    def test_lfs_identity_failure_disables_shadow_but_runs_asd(self):
        session, _, _ = shadow_session()
        with patch.object(command, 'preflight', return_value={}), \
             patch.object(command, 'ShadowSession', return_value=session), \
             patch('asd.pipeline_adapter.ASDAdapter'), \
             patch.object(command, 'file_identity', side_effect=RuntimeError('LFS pointer')), \
             patch.object(command, 'run_file') as run_file, \
             patch.object(command, 'write_results'), \
             contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(command.main(['--source', 'fake.mp4', '--voiceprint', 'shadow']), 0)
        run_file.assert_called_once()
        self.assertIn('LFS pointer', session.summary()['error'])

    def test_audio_never_advances_beyond_each_media_frame(self):
        cap = Mock()
        cap.get.return_value = 10.0
        cap.read.return_value = (True, object())
        end = 0.0
        raw = Mock(last_faces=[])
        raw.finish.return_value = []
        def audio(pcm, timestamp):
            nonlocal end
            self.assertAlmostEqual(timestamp, end)
            end = timestamp + len(pcm) / 32000
            return []
        def video(frame, timestamp):
            self.assertLessEqual(end, timestamp + 1e-9)
            return []
        raw.audio.side_effect, raw.video.side_effect = audio, video
        with patch.object(cv2, 'VideoCapture', return_value=cap), \
             patch.object(command, 'extract_audio', return_value=bytes(64000)):
            command.run_file(command.parse_args(['--source', 'fake.mp4', '--duration', '.31']),
                             config(), command.AdapterOwner(raw), Mock(), None, None, stats())
        self.assertEqual(raw.video.call_count, 4)
        self.assertAlmostEqual(end, .31)


if __name__ == '__main__':
    unittest.main()
