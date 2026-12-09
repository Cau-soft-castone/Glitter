"""실제 음성 정확도와 별개로 등록·보류·시간 정합의 계약을 검증한다."""
import sys
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from voiceprint import ExtractionJob, VoiceprintConfig, VoiceprintCore
from voiceprint.core import PCMTimeRing


def events(start=0., duration=1.5, track=0, score=2., other=None):
    batch = []
    for index in range(int(np.ceil(duration/.04))):
        left, right = start+index*.04, min(start+duration, start+(index+1)*.04)
        batch.append(dict(t_start=left, t_end=right, track_id=track,
                          score=score, bbox=(10., 10., 100., 100.)))
        if other is not None:
            batch.append(dict(t_start=left, t_end=right, track_id=other,
                              score=-1., bbox=(200., 10., 100., 100.)))
    return batch


def ingest(core, start=0., track=0, other=None, pcm=None):
    if pcm is None:
        pcm = np.full(24000, 1000, dtype=np.int16)
    assert core.push_audio(pcm, start)
    assert core.push_events(events(start, track=track, other=other), observed_at=start+1.5)
    return core.prepare(start, start+1.5, now=start+1.5)


class RingTests(unittest.TestCase):
    def test_copy_and_exact_sample_boundaries(self):
        ring = PCMTimeRing(1.)
        pcm = np.arange(320, dtype=np.int16)
        ring.push(pcm, 0.)
        pcm[:] = -1
        np.testing.assert_array_equal(ring.read(0., .02), np.arange(320))
        out = ring.read(0., .02)
        out[:] = -2
        self.assertEqual(ring.read(0., .02)[0], 0)

    def test_gap_pending_expired_and_out_of_order(self):
        ring = PCMTimeRing(1.)
        ring.push(np.ones(1600, dtype=np.int16), 0.)
        ring.push(np.ones(1600, dtype=np.int16), .2)
        with self.assertRaisesRegex(ValueError, 'audio_gap'):
            ring.read(0., .3)
        with self.assertRaisesRegex(ValueError, 'audio_pending'):
            ring.read(.2, .4)
        with self.assertRaisesRegex(ValueError, 'audio_out_of_order'):
            ring.push(np.ones(10, dtype=np.int16), .1)
        ring.push(np.ones(16000, dtype=np.int16), 1.)
        with self.assertRaisesRegex(ValueError, 'buffer_expired'):
            ring.read(0., .1)
        self.assertEqual(len(ring.samples), 16000)

    def test_only_int16_mono_or_even_bytes(self):
        for invalid in (b'x', np.ones(10), np.ones((10, 1), dtype=np.int16)):
            with self.subTest(kind=type(invalid)):
                with self.assertRaises(ValueError):
                    PCMTimeRing(1.).push(invalid, 0.)
        ring = PCMTimeRing(1.)
        ring.push(np.array([1, -2], dtype='<i2').tobytes(), 0.)
        self.assertEqual(ring.read(0., 2/16000).tolist(), [1, -2])


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.cfg = VoiceprintConfig(allow_asd_only=True)
        self.core = VoiceprintCore(self.cfg)

    def check_reason(self, reason, start=0., end=1.5, **kwargs):
        result = self.core.prepare(start, end, now=end, **kwargs)
        self.assertEqual(result.reason, reason)
        self.assertNotIsInstance(result, ExtractionJob)
        return result

    def test_initial_plus_two_independent_utterances_confirm_without_all_faces_speaking(self):
        self.assertEqual(self.core.profiles, ())
        first = self.core.complete(ingest(self.core, other=1), [1, 0])
        second = self.core.complete(ingest(self.core, 1.7, other=1), [1, 0])
        third = self.core.complete(ingest(self.core, 3.4, other=1), [1, 0])
        self.assertEqual([first.status, second.status, third.status], ['candidate', 'candidate', 'confirmed'])
        self.assertEqual(first.candidate_id, third.confirmed_id)
        self.assertEqual(third.reason, 'asd_only_overlap_unverified')
        self.assertEqual(self.core.profiles[0]['confirmations'], 2)
        self.assertEqual(third.raw_track, 0)

    def test_wrong_repeated_asd_association_can_confirm_circular_evidence_limitation(self):
        # 가짜 정답상 실제 목소리는 B지만 ASD가 계속 A(track=0)로 잘못 붙인 상황.
        # 독립 창 횟수는 잘못된 귀속을 검증하는 별도 정답 근거가 아니다.
        for start in (0., 1.7, 3.4):
            result = self.core.complete(ingest(self.core, start, track=0), [0, 1])
        self.assertEqual(result.status, 'confirmed')
        self.assertEqual(result.reason, 'asd_only_overlap_unverified')

    def test_strict_overlap_default_known_mixed_and_explicit_trusted(self):
        self.core = VoiceprintCore()
        ingest(self.core)
        self.check_reason('overlap_unverified')
        self.check_reason('mixed_audio', overlap_free=False)
        job = self.core.prepare(0., 1.5, now=1.5, overlap_free=True)
        self.assertIsInstance(job, ExtractionJob)
        self.assertEqual(self.core.complete(job, [1, 0]).reason, 'trusted_evidence')

    def test_public_input_and_pcm_copied_not_mutated(self):
        pcm = np.full(24000, 1000, dtype=np.int16)
        batch = events(track=17)
        self.core.push_audio(pcm, 0.)
        self.core.push_events(batch, observed_at=1.5)
        pcm[:] = 0
        batch[0]['track_id'] = 999
        job = self.core.prepare(0., 1.5, now=1.5)
        self.assertEqual(job.raw_track, 17)
        self.assertTrue(np.all(job.pcm == 1000))
        self.assertFalse(job.pcm.flags.writeable)

    def test_multiple_active_competitors_abstain_regardless_of_score_margin(self):
        self.core.push_audio(np.ones(24000, dtype=np.int16)*1000, 0.)
        batch = events(other=1)
        for event in batch:
            if event['track_id'] == 1:
                event['score'] = .01
        self.core.push_events(batch, observed_at=1.5)
        self.check_reason('multiple_active')

    def test_mixed_tracks_and_unstable_face(self):
        for kind, reason in (('track', 'mixed_tracks'), ('bbox', 'unstable_face')):
            self.core.reset()
            self.core.push_audio(np.ones(24000, dtype=np.int16)*1000, 0.)
            batch = events()
            if kind == 'track':
                batch[-1]['track_id'] = 1
            else:
                batch[-1]['bbox'] = (500, 500, 100, 100)
            self.core.push_events(batch, observed_at=1.5)
            self.check_reason(reason)

    def test_invalid_numeric_negative_track_and_future_evidence_poison_batch(self):
        for key, value in (('track_id', -1), ('track_id', True), ('score', float('nan')),
                           ('bbox', (0, 0, float('inf'), 20)), ('t_end', 2.)):
            with self.subTest(key=key, value=value):
                self.core.reset()
                self.core.push_audio(np.ones(24000, dtype=np.int16)*1000, 0.)
                batch = events(other=1)
                batch[1][key] = value
                self.assertFalse(self.core.push_events(batch, observed_at=1.5))
                self.check_reason('invalid_evidence')
                self.assertEqual(self.core.profiles, ())

    def test_capacity_eviction_cannot_turn_competing_faces_into_single_speaker(self):
        self.core = VoiceprintCore(replace(self.cfg, max_events=2))
        self.core.push_audio(np.ones(48000, dtype=np.int16)*1000, 0.)
        competitor = dict(t_start=0., t_end=1.5, track_id=1, score=1., bbox=(0, 0, 10, 10))
        winner = dict(competitor, track_id=0, score=2.)
        self.assertTrue(self.core.push_events([competitor, winner], observed_at=1.5))
        self.check_reason('multiple_active')
        later = dict(winner, t_start=2., t_end=2.04)
        self.assertTrue(self.core.push_events([later], observed_at=2.04))
        self.check_reason('evidence_capacity')
        self.assertEqual(self.core.counters['evidence_evicted'], 1)

    def test_evidence_gap_and_coverage_have_separate_limits(self):
        for remove, expected in (([10, 11], None), ([10, 11, 12, 13], 'evidence_gap'),
                                 ([2, 8, 14, 20], 'evidence_coverage')):
            self.core.reset()
            self.core.push_audio(np.ones(24000, dtype=np.int16)*1000, 0.)
            batch = [e for i, e in enumerate(events()) if i not in remove]
            self.core.push_events(batch, observed_at=1.5)
            if expected:
                self.check_reason(expected)
            else:
                self.assertIsInstance(self.core.prepare(0., 1.5, now=1.5), ExtractionJob)

    def test_pending_missing_audio_evidence_short_and_quality_reasons(self):
        self.assertEqual(self.check_reason('audio_pending').status, 'pending')
        self.core.push_audio(np.zeros(24000, dtype=np.int16), 0.)
        self.assertEqual(self.check_reason('evidence_pending').status, 'pending')
        self.core.push_events([], observed_at=1.5)
        self.check_reason('no_evidence')
        self.core.push_events(events(), observed_at=1.5)
        self.check_reason('short', end=.5)
        self.check_reason('low_rms')
        self.core.reset()
        ingest(self.core, pcm=np.full(24000, 32767, dtype=np.int16))
        self.check_reason('clipped_audio')

    def test_audio_gap_never_uses_evidence_gap_allowance(self):
        self.core.push_audio(np.ones(12000, dtype=np.int16)*1000, 0.)
        self.core.push_audio(np.ones(11999, dtype=np.int16)*1000, .7500625)
        self.core.push_events(events(), observed_at=1.5)
        self.check_reason('audio_gap')

    def test_invalid_embeddings_never_create_profiles(self):
        job = ingest(self.core)
        for vector in ([0, 0], [np.nan, 1], [np.inf, 0], [[1, 0]], []):
            self.assertEqual(self.core.complete(job, vector).status, 'abstain')
            self.assertEqual(self.core.profiles, ())
        result = self.core.complete(job, [3, 4])
        self.assertEqual(result.status, 'candidate')
        self.assertAlmostEqual(np.linalg.norm(self.core._profiles[0].vector), 1.)

    def test_nonoverlap_and_min_total_both_required(self):
        self.core = VoiceprintCore(replace(self.cfg, min_total_s=6.))
        job = ingest(self.core)
        self.core.complete(job, [1, 0])
        self.assertEqual(self.core.complete(job, [1, 0]).reason, 'noncausal_segment')
        result = self.core.complete(ingest(self.core, 1.5), [1, 0])
        self.assertEqual(result.reason, 'not_independent')
        for start in (3.2, 4.9):
            result = self.core.complete(ingest(self.core, start), [1, 0])
        self.assertEqual(result.status, 'candidate')
        self.assertEqual(self.core.complete(ingest(self.core, 6.6), [1, 0]).status, 'confirmed')

    def test_absolute_threshold_single_candidate_and_multi_candidate_margin(self):
        self.core.complete(ingest(self.core), [1, 0])
        result = self.core.complete(ingest(self.core, 1.7), [.8, .6])
        self.assertEqual(result.reason, 'low_similarity')
        self.assertIsNone(result.margin)
        self.core.complete(ingest(self.core, 3.4, track=1), [0, 1])
        self.core.config = replace(self.cfg, cosine_threshold=.65)
        result = self.core.complete(ingest(self.core, 5.1, track=2), [1, 1])
        self.assertEqual(result.reason, 'ambiguous_margin')
        self.assertAlmostEqual(result.margin, 0.)

    def test_confirmed_vector_frozen_uncertain_rejected_visible_faces_not_merged(self):
        for start in (0., 1.7, 3.4):
            self.core.complete(ingest(self.core, start), [1, 0])
        before = self.core._profiles[0].vector.copy()
        uncertain = self.core.complete(ingest(self.core, 5.1), [.7, .7])
        self.assertEqual(uncertain.status, 'abstain')
        conflict = self.core.complete(ingest(self.core, 6.8, track=1, other=0), [1, 0])
        self.assertEqual(conflict.reason, 'visible_identity_conflict')
        reentry = self.core.complete(ingest(self.core, 8.5, track=2), [1, .1])
        self.assertEqual(reentry.confirmed_id, 'speaker-1')
        self.assertEqual(reentry.raw_track, 2)
        np.testing.assert_array_equal(before, self.core._profiles[0].vector)

    def test_reset_and_late_conflicting_evidence_discard_jobs(self):
        job = ingest(self.core)
        self.core.push_events(events(track=1), observed_at=1.5)
        self.assertEqual(self.core.complete(job, [1, 0]).reason, 'multiple_active')
        self.core.reset()
        self.assertEqual(self.core.complete(job, [1, 0]).reason, 'session_reset')
        self.assertEqual(self.core.profiles, ())

    def test_profile_capacity_dimension_and_metadata_only(self):
        self.core = VoiceprintCore(replace(self.cfg, max_profiles=1))
        first = self.core.complete(ingest(self.core), [1, 0])
        job = ingest(self.core, 1.7, track=1)
        self.assertEqual(self.core.complete(job, [1, 0, 0]).reason, 'embedding_dimension')
        self.assertEqual(self.core.complete(job, [0, 1]).reason, 'profile_capacity')
        self.assertNotIn('pcm', first.to_dict())
        self.assertNotIn('vector', self.core.profiles[0])

    def test_settings_validation_and_no_future_segment(self):
        for kwargs in ({'min_confirmations': 1}, {'job_ttl_s': float('nan')},
                       {'queue_size': 0}, {'min_segment_s': 40.}, {'min_asd_score': 0.}):
            with self.assertRaises(ValueError):
                VoiceprintConfig(**kwargs)
        self.assertEqual(VoiceprintConfig.from_mapping({'model_path': 'unused'}), VoiceprintConfig())
        ingest(self.core)
        self.assertEqual(self.core.prepare(0., 1.5, now=1.).reason, 'audio_pending')


if __name__ == '__main__':
    unittest.main()
