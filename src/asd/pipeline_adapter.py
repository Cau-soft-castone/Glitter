"""DeepTalk의 프레임별 판정을 SpeakerEvent로 변환한다.

기존 독립 실행은 수정하지 않는다. 한 작업자 스레드에서만 호출해야 한다.
DeepTalk 내부는 perf_counter 시간, 반환 이벤트는 세션 경과 초를 사용한다.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import math

import cv2
from deeptalk_asd import ASDDetectorFactory, AudioFrame, VideoFrame, VideoBufferType, TurnState
from . import asd_patches
from .track_alias import TrackAliaser


class ASDAdapter:
    def __init__(self, settings, origin):
        """settings 는 config.yaml 의 asd 절 (eval_interval / eval_window / min_window / face_max_age / min_face_px / model_dir)."""
        self.settings = settings
        self.origin = origin
        self.audio_end = self.video_end = self.emitted_end = 0.0
        self.boxes = {}               # raw face id → (bbox, 마지막 시각). DeepTalk 결과 조회용이라 raw id 유지
        self.last_faces = []
        # 위치 기반 id 승계 (FR-03). 이벤트와 last_faces 의 track_id 는 승계된 안정 id 다.
        self.aliaser = TrackAliaser(settings.get('reid_iou') or 0.3, settings.get('reid_gap_s') or 2.0)
        self.speech = deque()
        # 비동기 평가: 점수 계산(ONNX, GIL 해제)을 별도 스레드에서 돌려 검출·버퍼 적재가 멈추지 않게 한다.
        # 10/9 3인 라이브에서 동기 계산이 틱당 300ms 를 넘어 프레임 62% 가 버려지고 점수가 무너졌다.
        self.async_eval = bool(settings.get('async_eval', False))
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='asd-eval') if self.async_eval else None
        self._pending = None          # (future, ctx)
        self._ready = []              # 완료된 비동기 평가에서 나온 이벤트
        asd_patches.apply(ort_threads=settings.get('ort_threads'), crop_face_px=settings.get('crop_face_px'))
        model_dir = str(Path(settings['model_dir']).expanduser())
        self.detector = ASDDetectorFactory(
            face_detector={'type': 'inspireface'},
            turn_detector={'type': 'silero-vad', 'model_dir': model_dir},
            speaker_detector={'type': 'LR-ASD-ONNX', 'model_dir': model_dir},
        ).create()
        if self.detector is None:
            raise RuntimeError('ASD 모델 생성에 실패했습니다.')

    def set_origin(self, origin):
        self.origin = origin

    def video(self, frame, timestamp):
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        height, width = rgb.shape[:2]
        faces = self.detector.append_video(VideoFrame(width=width, height=height,
            type=VideoBufferType.RGB24, data=rgb.tobytes()), self.origin + timestamp)
        self.last_faces = []
        detected = []
        for face in faces or []:
            r = face.face_rectangle
            pose = getattr(face, 'head_pose', None)
            pose_values = tuple(getattr(pose, name, None) for name in ('yaw', 'pitch', 'roll'))
            bbox = tuple(float(v) for v in (r.x, r.y, r.width, r.height))
            self.boxes[int(face.id)] = (bbox, timestamp)
            detected.append((int(face.id), bbox, pose_values))
        aliaser = getattr(self, 'aliaser', None)        # 테스트가 __new__ 로 만든 어댑터는 승계 없이 raw id
        stable = (aliaser.resolve([(raw, bbox) for raw, bbox, _ in detected], timestamp)
                  if aliaser else {raw: raw for raw, _, _ in detected})
        for raw, bbox, pose_values in detected:
            self.last_faces.append({'track_id': stable[raw], 'bbox': bbox, 'head_pose': pose_values})
        self.video_end = timestamp
        return self._evaluate()

    def audio(self, pcm, timestamp):
        end = timestamp + len(pcm) / 32000
        utterance = self.detector.append_audio(AudioFrame(data=pcm, sample_rate=16000,
            num_channels=1, samples_per_channel=len(pcm)//2), self.origin + end)
        if utterance and utterance.turn_state in (
            TurnState.TURN_START, TurnState.TURN_CONTINUE, TurnState.TURN_CONFIRMED,
            TurnState.TURN_SILENCE, TurnState.TURN_END):
            self.speech.append((timestamp, end))
        self.audio_end = end
        return self._evaluate()

    def _evaluate(self, final=False):
        events = self._drain(wait=final)
        end = min(self.audio_end, self.video_end)
        if end - self.emitted_end < (0 if final else self.settings['eval_interval']):
            return events
        if end <= self.emitted_end or end < self.settings['min_window']:
            return events
        if getattr(self, '_pending', None) is not None:
            return events                      # 직전 평가가 아직 도는 중이면 이번 틱은 건너뜀
        start = max(0, end - self.settings['eval_window'])
        ctx = {'start': start, 'end': end, 'emitted_end': self.emitted_end,
               'boxes': dict(self.boxes), 'speech': list(self.speech)}
        # VAD 발화 구간이 창에 하나도 없으면 점수 계산을 건너뛴다(침묵 중 CPU 절약).
        # 이벤트는 어차피 발화 구간과 겹치는 프레임만 만들므로 결과는 같다.
        has_speech = any(min(end, b) > max(start, a) for a, b in self.speech)
        if has_speech and getattr(self, 'async_eval', False) and not final:
            fresh = {int(t) for t, (box, seen) in self.boxes.items()
                     if end - seen <= self.settings['face_max_age'] and box[2] >= self.settings['min_face_px']}
            snap = asd_patches.snapshot_buffers(self.detector, tracks=fresh)
            fut = self._executor.submit(asd_patches.evaluate_frames, self.detector,
                                        self.origin + start, self.origin + end, 3, snap)
            self._pending = (fut, ctx)
        elif has_speech:
            result = asd_patches.evaluate_frames(self.detector, self.origin + start, self.origin + end)
            events.extend(self._events_from(result, ctx))
        self.emitted_end = end
        cutoff = end - self.settings['eval_window']
        while self.speech and self.speech[0][1] < cutoff:
            self.speech.popleft()
        self.boxes = {k:v for k,v in self.boxes.items() if end-v[1] <= self.settings['face_max_age']}
        return events

    def _drain(self, wait=False):
        """완료된 비동기 평가 결과를 이벤트로 바꿔 돌려준다. wait=True 면 끝날 때까지 기다린다."""
        ready = getattr(self, '_ready', None)
        events = list(ready) if ready else []
        if ready: ready.clear()
        if getattr(self, '_pending', None) is None:
            return events
        fut, ctx = self._pending
        if wait or fut.done():
            self._pending = None
            try:
                result = fut.result()
            except Exception as exc:          # 평가 실패는 그 틱만 버리고 계속
                result = {}
            events.extend(self._events_from(result, ctx))
        return events

    def _events_from(self, result, ctx):
        end, emitted_end, boxes, speech = ctx['end'], ctx['emitted_end'], ctx['boxes'], ctx['speech']
        events = []
        # 유효한 트랙만 남긴다 (최근 박스가 있고 얼굴 폭이 기준 이상).
        usable_tracks = {}
        for track, (timeline, scores, valid) in result.items():
            box, seen = boxes.get(int(track), (None, -float('inf')))
            if box is None or end-seen > self.settings['face_max_age'] or box[2] < self.settings['min_face_px']:
                continue
            usable_tracks[int(track)] = (timeline, scores, valid, box)
        # 상대 규칙: 같은 시각에 최고 점수보다 rel_margin 이상 낮은 트랙은 "말하지 않음"으로 보고 이벤트를 내지 않는다.
        # 근거: 10/9 3인 리허설에서 화자가 1위인 프레임 87%, 타인 대비 차이 중앙값 +0.93 (절대 임계 재현율 22% → 상대 규칙 76%).
        # 1인이면 영향 없음. 동시 발화는 두 사람이 margin 안에 있으면 둘 다 남는다.
        margin = self.settings.get('rel_margin')
        top = None
        if margin and len(usable_tracks) > 1:
            top = {}
            for timeline, scores, valid, _ in usable_tracks.values():
                for ts_, sc_, ok_ in zip(timeline, scores, valid):
                    if ok_ and math.isfinite(float(sc_)):
                        key = round(float(ts_), 3)
                        top[key] = max(top.get(key, -float('inf')), float(sc_))
        for track, (timeline, scores, valid, box) in usable_tracks.items():
            for timestamp, score, usable in zip(timeline, scores, valid):
                if top is not None and usable and float(score) < top.get(round(float(timestamp), 3), -float('inf')) - margin:
                    continue
                left = max(emitted_end, float(timestamp)-self.origin)
                right = min(end, float(timestamp)-self.origin + 1/25)
                if not usable or right <= left or not math.isfinite(float(score)):
                    continue
                if not any(min(right,b) > max(left,a) for a,b in speech):
                    continue
                events.append({'t_start': left, 't_end': right, 'track_id': self._stable_id(int(track)),
                               'score': float(score), 'bbox': tuple(float(v) for v in box)})
        return events

    def _stable_id(self, raw):
        aliaser = getattr(self, 'aliaser', None)
        return aliaser.stable(raw) if aliaser else raw

    def finish(self):
        events = self._evaluate(final=True)
        if getattr(self, '_executor', None) is not None:
            self._executor.shutdown(wait=True)
        return events
