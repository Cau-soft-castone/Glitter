"""가짜 추출기로 큐·만료·reset/close 경쟁을 결정적으로 검증한다."""
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from voiceprint import ShadowWorker, VoiceprintConfig, VoiceprintCore
from test_voiceprint_core import ingest


class FakeExtractor:
    available = True

    def __init__(self, blocking=False, failure=None):
        self.started, self.release = Event(), Event()
        if not blocking:
            self.release.set()
        self.failure = failure
        self.calls = []
        self.active = self.max_active = 0

    def extract(self, pcm):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.calls.append(pcm.copy())
        self.started.set()
        try:
            if not self.release.wait(3.):
                raise RuntimeError('test timeout')
            if self.failure:
                raise self.failure
            return [1, 0]
        finally:
            self.active -= 1


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = VoiceprintConfig(allow_asd_only=True)
        self.core = VoiceprintCore(self.cfg)
        self.workers = []
        self.extractors = []

    def tearDown(self):
        for extractor in self.extractors:
            extractor.release.set()
        for worker in self.workers:
            self.assertTrue(worker.close())

    def worker(self, extractor=None):
        extractor = extractor or FakeExtractor()
        self.extractors.append(extractor)
        worker = ShadowWorker(self.core, extractor)
        self.workers.append(worker)
        return worker, extractor

    def test_offline_drain_deterministic_initial_plus_two(self):
        worker, extractor = self.worker()
        for start in (0., 1.7, 3.4):
            self.assertTrue(worker.submit(ingest(self.core, start)))
            self.assertTrue(worker.wait_idle(2.))
        results = worker.poll()
        self.assertEqual([r.status for r in results], ['candidate', 'candidate', 'confirmed'])
        self.assertEqual(extractor.max_active, 1)
        self.assertEqual(worker.counters['inferences'], 3)
        self.assertEqual(worker.poll(), [])

    def test_queue_bounded_nonblocking_and_pcm_is_copied(self):
        self.core = VoiceprintCore(replace(self.cfg, queue_size=1))
        jobs = [ingest(self.core, start) for start in (0., 1.7, 3.4)]
        worker, extractor = self.worker(FakeExtractor(blocking=True))
        self.assertTrue(worker.submit(jobs[0]))
        self.assertTrue(extractor.started.wait(1.))
        self.assertTrue(worker.submit(jobs[1]))
        jobs[1].pcm.flags.writeable = True
        jobs[1].pcm[:] = 2
        begin = time.monotonic()
        self.assertFalse(worker.submit(jobs[2]))
        self.assertLess(time.monotonic()-begin, .1)
        self.assertFalse(worker.wait_idle(.01))
        extractor.release.set()
        self.assertTrue(worker.wait_idle(2.))
        self.assertTrue(np.all(extractor.calls[1] == 1000))
        self.assertEqual(extractor.max_active, 1)
        self.assertIn('queue_full', [r.reason for r in worker.poll()])

    def test_queue_and_inference_expiry_discard_without_profiles(self):
        jobs = [ingest(self.core, start) for start in (0., 1.7)]
        worker, extractor = self.worker(FakeExtractor(blocking=True))
        now = [time.monotonic()]
        with patch('voiceprint.worker.monotonic', side_effect=lambda: now[0]):
            self.assertTrue(worker.submit(jobs[0]))
            self.assertTrue(extractor.started.wait(1.))
            self.assertTrue(worker.submit(jobs[1]))
            now[0] += 4.
            extractor.release.set()
            self.assertTrue(worker.wait_idle(2.))
        self.assertEqual({r.reason for r in worker.poll()}, {'inference_expired', 'queue_expired'})
        self.assertEqual(self.core.profiles, ())
        self.assertEqual(len(extractor.calls), 1)

    def test_reset_discards_inflight_queued_and_old_jobs(self):
        jobs = [ingest(self.core, start) for start in (0., 1.7)]
        worker, extractor = self.worker(FakeExtractor(blocking=True))
        self.assertTrue(worker.submit(jobs[0]))
        self.assertTrue(extractor.started.wait(1.))
        self.assertTrue(worker.submit(jobs[1]))
        worker.reset()
        extractor.release.set()
        self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(worker.poll(), [])
        self.assertEqual(self.core.profiles, ())
        self.assertEqual(len(extractor.calls), 1)
        self.assertTrue(worker.submit(jobs[0]))
        self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(worker.poll()[0].reason, 'session_reset')
        self.assertEqual(self.core.profiles, ())

    def test_close_discards_inflight_and_queued_resets_profiles_keeps_ready_metadata(self):
        self.core.complete(ingest(self.core), [1, 0])
        jobs = [ingest(self.core, start) for start in (1.7, 3.4)]
        worker, extractor = self.worker(FakeExtractor(blocking=True))
        self.assertTrue(worker.submit(jobs[0]))
        self.assertTrue(extractor.started.wait(1.))
        self.assertTrue(worker.submit(jobs[1]))
        self.assertFalse(worker.close(timeout=0.))
        self.assertEqual(self.core.profiles, ())
        extractor.release.set()
        self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(self.core.profiles, ())
        self.assertEqual(worker.poll(), [])
        self.assertFalse(worker.submit(jobs[0]))
        self.assertEqual(worker.poll()[0].reason, 'worker_closed')

    def test_model_failure_does_not_kill_worker_and_missing_model_rejects(self):
        worker, extractor = self.worker(FakeExtractor(failure=RuntimeError('broken')))
        self.assertTrue(worker.submit(ingest(self.core)))
        self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(worker.poll()[0].reason, 'model_error')
        self.assertEqual(self.core.profiles, ())
        extractor.failure = None
        self.assertTrue(worker.submit(ingest(self.core, 1.7)))
        self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(worker.poll()[0].status, 'candidate')
        extractor.available = False
        self.assertFalse(worker.submit(ingest(self.core, 3.4)))
        self.assertEqual(worker.poll()[0].reason, 'model_unavailable')

    def test_results_bounded_and_close_preserves_ready_results(self):
        self.core = VoiceprintCore(replace(self.cfg, result_queue_size=1))
        worker, _ = self.worker()
        for start in (0., 1.7):
            self.assertTrue(worker.submit(ingest(self.core, start)))
            self.assertTrue(worker.wait_idle(2.))
        self.assertEqual(worker.counters['result_dropped'], 1)
        self.assertTrue(worker.close())
        self.assertEqual(len(worker.poll()), 1)

    def test_submit_does_not_wait_for_worker_lock(self):
        worker, _ = self.worker()
        job = ingest(self.core)
        locked, release = Event(), Event()
        from threading import Thread
        def hold():
            with worker._condition:
                locked.set()
                release.wait(2.)
        thread = Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(locked.wait(1.))
            begin = time.monotonic()
            self.assertFalse(worker.submit(job))
            self.assertLess(time.monotonic()-begin, .1)
        finally:
            release.set()
            thread.join()
        self.assertEqual(worker.counters['submit_busy'], 1)


if __name__ == '__main__':
    unittest.main()
