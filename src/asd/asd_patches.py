"""
asd_patches.py — findings.md §J 제안 1·2 를 pip 패키지 수정 없이 적용하는 monkeypatch.

  patch 1 (resample) : LRASDOnnxSpeakerDetector.append_video 의 프레임 보관 규칙을
                       "마지막 보관 프레임과 간격 >= 1/25s" → "25fps 격자" 로 교체.
                       (원래 규칙은 30fps 입력을 15fps, 25fps 입력을 17fps 로 깎았다. §J.2)
                       덤으로 트랙 만료(max_track_age)를 벽시계 대신 create_time 기준으로 판단해
                       오프라인 처리 속도와 무관하게 동작하도록 한다.
  patch 2 (crop)     : 모델 입력 크롭을 라이브 경로의 "타이트 bbox → 입 중심 112" 에서
                       학습 관례인 "bbox 1.4배 확장 → 224 → 중앙 112" 로 교체. (§J.1 E vs 기준선)
                       ASD.append_video 에서 원본 프레임으로 크롭을 만들어 FaceData 에 실어 보내고,
                       _extract_mouth_image 가 그것을 우선 사용한다.

  patch 3 (frames)   : evaluate_frames(asd, start, end) — 창 안의 트랙별 "프레임별" 점수.
                       (오디오 임베딩 1회 + 트랙별 visual/backend 순차; 배치는 오히려 느림) 패키지 evaluate() 는 발화당 스칼라 1개만 주므로
                       슬라이딩 판정(§J.3 제안 4)에 필요. apply() 와 무관하게 항상 사용 가능.

사용:
    import asd_patches
    asd_patches.apply()              # 둘 다
    asd_patches.apply(crop=False)    # 리샘플만
"""
import time
import cv2
import numpy as np

from deeptalk_asd.asd import ASD
from deeptalk_asd.speaker_detector.interface import FaceData
from deeptalk_asd.speaker_detector.lrasd_onnx import LRASDOnnxSpeakerDetector
from deeptalk_asd.face_detector.inspireface_detector import InspireFaceDetector

CROP_SCALE = 0.40          # TalkNet/LR-ASD 관례 (AVA 실측 최적, cs=0.5 는 -1.5)
_GRID_TOL = 1e-6

_orig = {}


# ── patch 1: 25fps 격자 리샘플 ─────────────────────────
def _append_video_grid(self, face_data_list, create_time=None):
    if create_time is None:
        create_time = time.perf_counter()
    self.last_video_timestamp = create_time
    if not hasattr(self, "_next_grid"):
        self._next_grid = {}
    itv = self._min_frame_interval

    for face_data in face_data_list:
        track_id = face_data.id
        nxt = self._next_grid.get(track_id, create_time)
        if create_time + _GRID_TOL < nxt:
            continue                                    # 아직 다음 격자 전
        # 격자 전진. 한 칸 이상 늦었으면(카메라 끊김/드롭) 현재 시각에 재정렬
        self._next_grid[track_id] = (nxt if create_time - nxt < itv else create_time) + itv
        self._last_appended_video_time[track_id] = create_time

        mouth_img = self._extract_mouth_image(face_data)
        if mouth_img is not None:
            self.video_buffer[track_id].append((mouth_img, create_time))
            self.last_face_timestamps[track_id] = create_time

    _cleanup_stale_by_timeline(self, create_time)


def _cleanup_stale_by_timeline(self, now):
    """원본 _cleanup_old_tracks 와 동일하되 벽시계 대신 호출자 시간축(create_time) 기준.
    오프라인 처리(실시간보다 느리거나 빠름)에서도 만료 판단이 일관된다."""
    stale = [tid for tid, last in self.last_face_timestamps.items()
             if now - last > self.max_track_age]
    for tid in stale:
        self.video_buffer.pop(tid, None)
        self.last_face_timestamps.pop(tid, None)
        self._last_appended_video_time.pop(tid, None)
        self.voice_profiles.pop(tid, None)
        self._next_grid.pop(tid, None)


# ── patch 2: 학습 관례 크롭 ────────────────────────────
def talknet_crop(bgr, x, y, w, h, crop_scale=CROP_SCALE):
    """bbox(px) → 확장 크롭 → 224 gray → 중앙 112. eval_ava_map.crop_face(mode=talknet) 와 동일."""
    cx, cy = x + w / 2.0, y + h / 2.0
    bs = max(w, h) / 2.0
    if bs < 1:
        return None
    bsi = int(bs * (1 + 2 * crop_scale)) + 1
    pad = np.pad(bgr, ((bsi, bsi), (bsi, bsi), (0, 0)), "constant", constant_values=110)
    my, mx = cy + bsi, cx + bsi
    face = pad[int(my - bs):int(my + bs * (1 + 2 * crop_scale)),
               int(mx - bs * (1 + crop_scale)):int(mx + bs * (1 + crop_scale))]
    if face.size == 0:
        return None
    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (224, 224))
    return gray[56:168, 56:168]


def _asd_append_video_crop(self, video_frame, create_time=None):
    face_profiles = self._face_detector.detect(video_frame)
    if face_profiles:
        bgr = None
        face_data_list = []
        for p in face_profiles:
            if p.face_image is None:
                continue
            r = p.face_rectangle
            fd = FaceData(id=p.id, face_image=p.face_image,
                          face_rect_x=r.x, face_rect_y=r.y,
                          face_rect_width=r.width, face_rect_height=r.height,
                          five_key_points=p.five_key_points)
            if bgr is None:
                bgr = InspireFaceDetector._video_frame_to_bgr(video_frame)
            fd.asd_crop = talknet_crop(bgr, r.x, r.y, r.width, r.height)
            face_data_list.append(fd)
        if face_data_list:
            self._speaker_detector.append_video(face_data_list, create_time)
    return face_profiles


def _extract_mouth_image_patched(self, face_data):
    crop = getattr(face_data, "asd_crop", None)
    if crop is not None:
        return crop
    return _orig["extract"](self, face_data)       # 크롭 없으면 원래 동작


# ── patch 3: 창 단위 프레임별 점수 (배치) ────────────────
def evaluate_frames(asd, start_time, end_time, min_frames=3):
    """[start_time, end_time] 창의 트랙별 프레임 점수.

    Returns:
        dict: track_id -> (timeline(n,), scores(n,), valid(n,) bool)
        timeline 은 창 시작부터 25fps 격자. valid 는 그 시점 근처(±60ms)에 실제 프레임이 있었는지.
        점수는 원시 로짓(양수=말함). 음성/영상 버퍼가 비었거나 창이 버퍼 밖이면 {}.
    비고: 성문(voiceprint) 융합은 하지 않는다(발화 단위 evaluate 전용 휴리스틱).
    """
    sd = asd._speaker_detector
    if not sd.audio_buffer or not sd.video_buffer:
        return {}
    af, _, es, ee = sd._prepare_audio_features(start_time, end_time)
    if es is None or ee - es < 0.2:
        return {}
    n = max(2, int(round((ee - es) * sd.video_frame_rate)))
    timeline = es + np.arange(n) / sd.video_frame_rate

    tids, vids, valids = [], [], []
    for tid, frames in list(sd.video_buffer.items()):
        sel = [(f, t) for f, t in frames if es - 0.1 <= t <= ee + 0.1]
        if len(sel) < min_frames:
            continue
        ts = np.array([t for _, t in sel])
        idx = np.abs(timeline[:, None] - ts[None, :]).argmin(axis=1)
        valid = np.abs(timeline - ts[idx]) <= 0.06
        vids.append(np.array([sel[i][0] for i in idx], dtype=np.float32))
        valids.append(valid)
        tids.append(tid)
    if not tids:
        return {}

    target = n * 4
    if af.shape[0] < target:
        af = np.pad(af, ((0, target - af.shape[0]), (0, 0)), "wrap")
    af = af[:target, :]
    # 오디오 임베딩은 1회, 트랙은 순차. (visual_frontend 는 B=2 배치가 B=1 의 5배 느려 배치가 손해)
    a_emb = sd.sess_audio.run(None, {"audio_feature": af[None, ...]})[0]
    out = {}
    for tid, vid, valid in zip(tids, vids, valids):
        v_emb = sd.sess_visual.run(None, {"visual_feature": vid[None, ...]})[0]
        sc = sd.sess_backend.run(None, {"audio_embed": a_emb, "visual_embed": v_emb})[0]
        out[tid] = (timeline, np.asarray(sc, dtype=np.float32).reshape(-1)[:n], valid)
    return out


# ── 적용/해제 ──────────────────────────────────────────
def apply(resample=True, crop=True):
    applied = []
    if resample and "append_video" not in _orig:
        _orig["append_video"] = LRASDOnnxSpeakerDetector.append_video
        LRASDOnnxSpeakerDetector.append_video = _append_video_grid
        applied.append("resample(25fps grid)")
    if crop and "extract" not in _orig:
        _orig["extract"] = LRASDOnnxSpeakerDetector._extract_mouth_image
        _orig["asd_append"] = ASD.append_video
        LRASDOnnxSpeakerDetector._extract_mouth_image = _extract_mouth_image_patched
        ASD.append_video = _asd_append_video_crop
        applied.append(f"crop(talknet cs={CROP_SCALE})")
    return applied


def revert():
    if "append_video" in _orig:
        LRASDOnnxSpeakerDetector.append_video = _orig.pop("append_video")
    if "extract" in _orig:
        LRASDOnnxSpeakerDetector._extract_mouth_image = _orig.pop("extract")
        ASD.append_video = _orig.pop("asd_append")
