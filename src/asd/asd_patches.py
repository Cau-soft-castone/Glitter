"""
asd_patches.py — experiments.md §2-J 제안 1·2 를 pip 패키지 수정 없이 적용하는 monkeypatch.

  patch 1 (resample) : LRASDOnnxSpeakerDetector.append_video 의 프레임 보관 규칙을
                       "마지막 보관 프레임과 간격 >= 1/25s" → "25fps 격자" 로 교체.
                       (원래 규칙은 30fps 입력을 15fps, 25fps 입력을 17fps 로 깎았다. §J.2)
                       덤으로 트랙 만료(max_track_age)를 벽시계 대신 create_time 기준으로 판단해
                       오프라인 처리 속도와 무관하게 동작하도록 한다.
  patch 2 (crop)     : 모델 입력 크롭을 라이브 경로의 "타이트 bbox → 입 중심 112" 에서
                       학습 관례인 "bbox 1.4배 확장 → 224 → 중앙 112" 로 교체. (§J.1 E vs 기준선)
                       ASD.append_video 에서 원본 프레임으로 크롭을 만들어 FaceData 에 실어 보내고,
                       _extract_mouth_image 가 그것을 우선 사용한다.

  patch 4 (vad_reset): SileroVAD.maybe_reset 의 5초 주기 상태 초기화를 벽시계(time.time) 대신
                       호출자 시간축(append_audio 의 create_time) 으로 센다. 파일 모드는 미디어 시간으로
                       돌기 때문에 원본대로면 처리 속도에 따라 초기화 간격이 달라져 결과가 바뀐다(§11).
                       라이브는 create_time ≈ 벽시계라 동작이 같다. create_time 이 없으면 원본 동작.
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
from deeptalk_asd.turn_detector.vad.silero_vad import SileroVAD, MODEL_RESET_STATES_TIME

CROP_SCALE = 0.40          # TalkNet/LR-ASD 관례 (AVA 실측 최적, cs=0.5 는 -1.5)
CROP_FACE_PX = None        # 크롭 전에 얼굴 패치를 이 폭(px)으로 줄인다. apply(crop_face_px=) 로 설정.
                           # 10/24 웹캠 1인 실측: 얼굴 290px 원본 발화 p50 -0.01 → 90px 축소 +0.42, 재현율@-0.4 68%→81%.
                           # 학습 데이터(AVA)의 작은 얼굴 분포에 맞추는 효과. None/0 = 끔.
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


# ── patch 4: VAD 상태 초기화를 호출자 시간축으로 ─────────
def _asd_append_audio_timeline(self, audio_frame, create_time=None):
    """ASD.append_audio 래퍼. 턴 검출기 안의 SileroVAD 에 이 청크의 create_time 을 알려 준다."""
    vad = getattr(getattr(self, "_turn_detector", None), "_vad", None)
    if vad is not None and create_time is not None:
        vad._timeline_now = float(create_time)
    return _orig["asd_append_audio"](self, audio_frame, create_time)


def _maybe_reset_timeline(self):
    """원본 maybe_reset 과 같은 5초 주기 초기화. 단 시계가 벽시계가 아니라 append_audio 의 create_time.
    create_time 을 받은 적이 없으면(패키지를 다른 경로로 쓸 때) 원본 동작으로 돌아간다.
    시간축이 뒤로 가면(새 파일·origin 변경) 기준점만 다시 잡고 초기화하지 않는다."""
    now = getattr(self, "_timeline_now", None)
    if now is None:
        return _orig["vad_maybe_reset"](self)
    last = getattr(self, "_timeline_last_reset", None)
    if last is None or now < last:
        self._timeline_last_reset = now
        return
    if now - last >= MODEL_RESET_STATES_TIME:
        self._init_states()
        self._timeline_last_reset = now


# ── patch 2: 학습 관례 크롭 ────────────────────────────
def talknet_crop(bgr, x, y, w, h, crop_scale=CROP_SCALE):
    """bbox(px) → 확장 크롭 → 224 gray → 중앙 112. eval_ava_map.crop_face(mode=talknet) 와 동일.
    CROP_FACE_PX 가 설정돼 있고 얼굴이 그보다 크면, 얼굴 주변 영역을 먼저 그 폭으로 축소한 뒤 같은 절차를 밟는다."""
    px = CROP_FACE_PX
    if px and max(w, h) > px:
        s = px / max(w, h)
        # 전체 프레임을 줄이지 않고 크롭에 필요한 주변 영역만 잘라 축소한다 (비용 절감).
        # _talknet_crop_raw 가 쓰는 범위: 중심에서 가로 ±bs(1+cs), 세로 -bs ~ +bs(1+2cs). 여유 10%.
        bs = max(w, h) / 2.0
        cx, cy = x + w / 2.0, y + h / 2.0
        rx, ry_up, ry_dn = bs * (1 + crop_scale) * 1.1, bs * 1.1, bs * (1 + 2 * crop_scale) * 1.1
        x0, y0 = max(0, int(cx - rx)), max(0, int(cy - ry_up))
        x1, y1 = min(bgr.shape[1], int(cx + rx) + 1), min(bgr.shape[0], int(cy + ry_dn) + 1)
        if x1 - x0 >= 2 and y1 - y0 >= 2:
            region = cv2.resize(bgr[y0:y1, x0:x1], None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            return _talknet_crop_raw(region, (x - x0) * s, (y - y0) * s, w * s, h * s, crop_scale)
    return _talknet_crop_raw(bgr, x, y, w, h, crop_scale)


def _talknet_crop_raw(bgr, x, y, w, h, crop_scale=CROP_SCALE):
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
def snapshot_buffers(asd, tracks=None):
    """append 가 일어나는 스레드에서 호출해 오디오·영상 버퍼의 사본을 만든다.
    evaluate_frames(..., snapshot=...) 를 다른 스레드에서 돌리기 위한 것. deque/dict 를 다른 스레드가
    순회하면 'mutated during iteration' 이 나므로 사본은 반드시 같은 스레드에서 뜬다.
    tracks 를 주면 그 트랙만 복사한다(최근 박스가 없거나 너무 작은 트랙은 어차피 이벤트가 안 되므로 계산 생략)."""
    sd = asd._speaker_detector
    return {
        "audio": np.array(sd.audio_buffer, dtype=np.int16),       # 최대 10초(160k 샘플), 복사 ~1ms
        "audio_end": sd.last_audio_timestamp,
        "video": {tid: list(frames) for tid, frames in sd.video_buffer.items()
                  if tracks is None or int(tid) in tracks},
    }


def _audio_features_from_snapshot(sd, snap, start_time, end_time):
    """패키지 _prepare_audio_features 와 같은 계산을 스냅샷 위에서 수행한다."""
    audio = snap["audio"]
    buf_len = len(audio)
    duration = buf_len / sd.audio_sample_rate
    buf_end = snap["audio_end"]
    buf_start = buf_end - duration
    if end_time - start_time > duration:
        return None, None, None
    es, ee = max(start_time, buf_start), min(end_time, buf_end)
    i0 = max(0, int((es - buf_start) * sd.audio_sample_rate))
    i1 = min(buf_len, int((ee - buf_start) * sd.audio_sample_rate))
    if i1 <= i0:
        return None, None, None
    return sd._preprocess_audio(audio[i0:i1]), es, ee


def evaluate_frames(asd, start_time, end_time, min_frames=3, snapshot=None):
    """[start_time, end_time] 창의 트랙별 프레임 점수.

    Returns:
        dict: track_id -> (timeline(n,), scores(n,), valid(n,) bool)
        timeline 은 창 시작부터 25fps 격자. valid 는 그 시점 근처(±60ms)에 실제 프레임이 있었는지.
        점수는 원시 로짓(양수=말함). 음성/영상 버퍼가 비었거나 창이 버퍼 밖이면 {}.
    snapshot 을 주면(snapshot_buffers) 그 사본만 읽으므로 다른 스레드에서 호출해도 안전하다.
    ONNX 세션은 run() 이 스레드 안전하다.
    비고: 성문(voiceprint) 융합은 하지 않는다(발화 단위 evaluate 전용 휴리스틱).
    """
    sd = asd._speaker_detector
    if snapshot is None:
        if not sd.audio_buffer or not sd.video_buffer:
            return {}
        af, _, es, ee = sd._prepare_audio_features(start_time, end_time)
        video_items = list(sd.video_buffer.items())
    else:
        if len(snapshot["audio"]) == 0 or not snapshot["video"]:
            return {}
        af, es, ee = _audio_features_from_snapshot(sd, snapshot, start_time, end_time)
        video_items = list(snapshot["video"].items())
    if es is None or ee - es < 0.2:
        return {}
    n = max(2, int(round((ee - es) * sd.video_frame_rate)))
    timeline = es + np.arange(n) / sd.video_frame_rate

    tids, vids, valids = [], [], []
    for tid, frames in video_items:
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


# ── patch 4: ONNX Runtime 스레드 제한 ──────────────────
def _limit_ort_threads(n):
    """LR-ASD 세션(audio/visual/backend)이 코어 전체를 잡지 않도록 intra_op 스레드를 제한한다.
    UI(cv2.dnn)·카메라·메인 스레드와 경합할 때 틱당 점수 계산이 2배 느려지는 것을 완화한다(10/9 실측 85→177ms).
    sess_options 를 직접 주는 세션(VAD 등)은 건드리지 않는다."""
    import onnxruntime as ort
    if "ort_session" in _orig:
        return
    _orig["ort_session"] = ort.InferenceSession

    class _Session(_orig["ort_session"]):
        def __init__(self, path_or_bytes, sess_options=None, providers=None, **kw):
            if sess_options is None:
                sess_options = ort.SessionOptions()
                sess_options.intra_op_num_threads = int(n)
                sess_options.inter_op_num_threads = 1
            super().__init__(path_or_bytes, sess_options, providers=providers, **kw)
    ort.InferenceSession = _Session


# ── 적용/해제 ──────────────────────────────────────────
def apply(resample=True, crop=True, ort_threads=None, crop_face_px=None, vad_reset=True):
    global CROP_FACE_PX
    applied = []
    CROP_FACE_PX = int(crop_face_px) if crop_face_px else None
    if CROP_FACE_PX:
        applied.append(f"crop_face_px={CROP_FACE_PX}")
    if ort_threads:
        _limit_ort_threads(ort_threads)
        applied.append(f"ort_threads={int(ort_threads)}")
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
    if vad_reset and "vad_maybe_reset" not in _orig:
        _orig["vad_maybe_reset"] = SileroVAD.maybe_reset
        _orig["asd_append_audio"] = ASD.append_audio
        SileroVAD.maybe_reset = _maybe_reset_timeline
        ASD.append_audio = _asd_append_audio_timeline
        applied.append(f"vad_reset(timeline {MODEL_RESET_STATES_TIME:g}s)")
    return applied


def revert():
    if "ort_session" in _orig:
        import onnxruntime as ort
        ort.InferenceSession = _orig.pop("ort_session")
    if "append_video" in _orig:
        LRASDOnnxSpeakerDetector.append_video = _orig.pop("append_video")
    if "extract" in _orig:
        LRASDOnnxSpeakerDetector._extract_mouth_image = _orig.pop("extract")
        ASD.append_video = _orig.pop("asd_append")
    if "vad_maybe_reset" in _orig:
        SileroVAD.maybe_reset = _orig.pop("vad_maybe_reset")
        ASD.append_audio = _orig.pop("asd_append_audio")
