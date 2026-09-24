"""DeepTalk의 프레임별 판정을 SpeakerEvent로 변환한다.

기존 독립 실행은 수정하지 않는다. 한 작업자 스레드에서만 호출해야 한다.
DeepTalk 내부는 perf_counter 시간, 반환 이벤트는 세션 경과 초를 사용한다.
"""
from collections import deque
from pathlib import Path
import math

import cv2
from deeptalk_asd import ASDDetectorFactory, AudioFrame, VideoFrame, VideoBufferType, TurnState
from . import asd_patches


class ASDAdapter:
    def __init__(self, settings, origin):
        """settings 는 config.yaml 의 asd 절 (eval_interval / eval_window / min_window / face_max_age / min_face_px / model_dir)."""
        self.settings = settings
        self.origin = origin
        self.audio_end = self.video_end = self.emitted_end = 0.0
        self.boxes = {}
        self.last_faces = []
        self.speech = deque()
        asd_patches.apply()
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
        for face in faces or []:
            r = face.face_rectangle
            pose = getattr(face, 'head_pose', None)
            pose_values = tuple(getattr(pose, name, None) for name in ('yaw', 'pitch', 'roll'))
            bbox = (r.x, r.y, r.width, r.height)
            self.boxes[int(face.id)] = (bbox, timestamp)
            self.last_faces.append({'track_id': int(face.id), 'bbox': tuple(float(v) for v in bbox),
                                    'head_pose': pose_values})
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
        end = min(self.audio_end, self.video_end)
        if end - self.emitted_end < (0 if final else self.settings['eval_interval']):
            return []
        if end <= self.emitted_end or end < self.settings['min_window']:
            return []
        start = max(0, end - self.settings['eval_window'])
        result = asd_patches.evaluate_frames(self.detector, self.origin + start, self.origin + end)
        events = []
        # 같은 프레임 시각의 박스를 사용하도록 최근 박스의 유효 시간을 제한한다.
        for track, (timeline, scores, valid) in result.items():
            box, seen = self.boxes.get(int(track), (None, -float('inf')))
            if box is None or end-seen > self.settings['face_max_age'] or box[2] < self.settings['min_face_px']:
                continue
            for timestamp, score, usable in zip(timeline, scores, valid):
                left = max(self.emitted_end, float(timestamp)-self.origin)
                right = min(end, float(timestamp)-self.origin + 1/25)
                if not usable or right <= left or not math.isfinite(float(score)):
                    continue
                if not any(min(right,b) > max(left,a) for a,b in self.speech):
                    continue
                events.append({'t_start': left, 't_end': right, 'track_id': int(track),
                               'score': float(score), 'bbox': tuple(float(v) for v in box)})
        self.emitted_end = end
        cutoff = end - self.settings['eval_window']
        while self.speech and self.speech[0][1] < cutoff:
            self.speech.popleft()
        self.boxes = {k:v for k,v in self.boxes.items() if end-v[1] <= self.settings['face_max_age']}
        return events

    def finish(self):
        return self._evaluate(final=True)
