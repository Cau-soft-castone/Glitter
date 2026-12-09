#!/usr/bin/env python3
"""
run_asd.py — DeepTalk-ASD 실측 래퍼 (Task 3 산출물) + 후처리 개선판

작업 지시서(task_asd_feasibility_check.md) Task 3의 요구를 충족하는 측정 래퍼.
데모를 그대로 쓰지 않고, 아래를 기록/개선한다:
  - 프레임별 처리 시간 → fps 통계 (평균/최소/최대)
  - 각 얼굴 트랙의 판정 결과와 신뢰도를 타임스탬프와 함께 CSV 저장
  - 결과 화면 오버레이 (박스 + 신뢰도 수치) + 세션 영상 저장
  - (확장) head_pose yaw/pitch/roll 기록 → 옆모습/대각선 각도별 정확도 분석용

── 후처리 개선(라이브 세션 분석으로 도출) ────────────────────────
  라이브 데이터에서 확인된 3대 불안정 요인을 래퍼 단에서 완화한다(모델 재학습 X):
    1) --speaking-threshold : 점수가 이 값 이상일 때만 '말하는 중'으로 인정
                              (듣는 사람의 약한 오탐 0.2~0.35 제거)
    2) --min-face           : 이 폭(px) 미만 얼굴은 하이라이트 대상에서 제외
                              (배경/원거리 작은 얼굴 노이즈 제거)
    3) --hold               : '말하는 중' 상태를 공간(위치) 기준으로 유지.
                              얼굴 track_id 가 바뀌어도 같은 위치면 초록 유지
                              ⚠ 12/1: 판정기(SlidingJudge)가 꺼진 뒤에도 그 자리를 hold 초 더 켜 두어
                              평가 CSV 의 소등 꼬리를 0.8초 부풀렸다(t1 오경보 44.9→31.8%). 기본 0(끔).
                              id 끊김은 src/asd/track_alias.py(FR-03) 가 맡는다.
  옵션을 0/끄기로 두면 원래(raw) 동작과 동일. 라이브로 값 조절하며 실험 가능.
  실행 시점 설정은 {tag}_run.json 으로 남겨 eval_session.py 가 판정값 출처로 쓴다(evaluation.md §3 결정 7).

두 가지 소스 지원:
  --source webcam         : 실시간 웹캠 + 마이크 (다인 환경 테스트용, Task 4)
  --source path/to.mp4    : 오프라인 비디오 파일 (ffmpeg로 오디오 추출)

시간축 규약(중요): 발화 유지(persist)·공간 유지(hold)·트랙 만료는 모두 "소스 시간축"으로 잰다.
  webcam → time.perf_counter() 실시간, video → t0 + 미디어 초. 벽시계를 쓰면 오프라인에서
  처리 속도(수백 fps)에 따라 0.5초 유지가 미디어 시간 수 초로 늘어나 CSV 가 왜곡된다.
CSV 의 timestamp 열: webcam = epoch 초(time.time()), video = 미디어 초(frame_idx / fps).

사용 예:
  python run_asd.py --source webcam --tag session1
  python run_asd.py --source webcam --speaking-threshold 0.5 --min-face 90
  python run_asd.py --source data/eval/20261106_3p_t1.mp4 --tag file_1201_t1 --headless   # 정량 평가용 CSV
  python run_asd.py --source demo.mp4 --tag offline_demo --hold 0.8   # 옛(11/29 이전) 위치 유지 동작 재현

의존성: deeptalk-asd, opencv-python, numpy, (webcam 시) pyaudio, (video 시) ffmpeg
"""
import os
import csv
import time
import argparse
import threading
import subprocess
from collections import defaultdict

import cv2
import numpy as np
import yaml

from deeptalk_asd import (
    ASDDetectorFactory, VideoFrame, VideoBufferType, AudioFrame, TurnState,
)
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src" / "asd"))
import asd_patches  # experiments.md §2-J 제안 1·2 (25fps 격자 리샘플 + 학습 관례 크롭)

# ── 상수 ─────────────────────────────────────────────
AUDIO_SAMPLE_RATE = 16000
AUDIO_CHUNK_MS = 30
AUDIO_CHUNK_SAMPLES = int(AUDIO_SAMPLE_RATE * AUDIO_CHUNK_MS / 1000)
_ROOT = pathlib.Path(__file__).resolve().parents[1]
with open(_ROOT / "config.yaml", encoding="utf-8") as _f:
    CFG = yaml.safe_load(_f)["asd"]          # 판정 튜닝값은 config.yaml 한 곳 (2026-09-22 통합)
SPEAKING_PERSIST_SEC = CFG["persist"]
EVAL_PREFIX_TRIM_SEC = 0.05
EVAL_SUFFIX_TRIM_SEC = 0.05
EVAL_MIN_CORE_SEC = 0.6

FONT = cv2.FONT_HERSHEY_SIMPLEX
COLOR_SPEAKING = (0, 255, 0)          # green (BGR) - primary speaker
COLOR_SPEAKING_2 = (255, 165, 0)      # blue - secondary speaker
COLOR_SILENT = (0, 0, 255)            # red - not speaking
COLOR_SMALL = (128, 128, 128)         # gray - min-face 미만(무시)
DEFAULT_CACHE = os.path.expanduser(CFG["model_dir"])


# ── 说话 상태 추적 (데모와 동일 로직, primary/secondary 구분) ──
class SpeakingStateTracker:
    def __init__(self, persist_sec=SPEAKING_PERSIST_SEC):
        self._speaking = {}        # track_id -> last-seen perf_counter
        self._persistent = set()   # 확정 발화자 (utterance 동안 유지)
        self._primary = -1
        self._lock = threading.Lock()
        self._persist = persist_sec

    def _update_primary(self, scores):
        best_tid, best = -1, 0.0
        for tid, s in scores.items():
            if s > best:
                best_tid, best = tid, s
        self._primary = best_tid

    def update_speakers(self, scores, now):
        if not scores:
            return
        with self._lock:
            for tid, s in scores.items():
                if s > 0:
                    self._speaking[tid] = now
            self._update_primary(scores)

    def set_persistent(self, scores):
        with self._lock:
            self._persistent = {tid for tid, s in scores.items() if s > 0}
            self._update_primary(scores)

    def clear_persistent(self):
        with self._lock:
            self._persistent.clear()

    def level(self, tid, now):
        """'primary' | 'secondary' | None"""
        with self._lock:
            if tid in self._persistent:
                return 'primary' if tid == self._primary else 'secondary'
            last = self._speaking.get(tid)
            if last is None:
                return None
            if now - last > self._persist:
                del self._speaking[tid]
                return None
            return 'primary' if tid == self._primary else 'secondary'

    def cleanup(self, now):
        with self._lock:
            for tid in [t for t, ts in self._speaking.items() if now - ts > self._persist]:
                del self._speaking[tid]


# ── 슬라이딩 판정 (§J.3 제안 4) ───────────────────────
class SlidingJudge:
    """
    발화 중 interval 마다 최근 window 초 창의 트랙별 "프레임별" 점수를 뽑아(asd_patches.evaluate_frames)
    최근 recent 초 평균을 그 트랙의 현재 점수로 삼는다. 켜짐/꺼짐은 히스테리시스(on_thr/off_thr).
    발화 단위 evaluate(구간 전체 평균 스칼라 1개, 0.5초 유지) 를 대체하며 SpeakingStateTracker 와
    같은 인터페이스(level/cleanup)를 제공한다. VAD 가 발화 중이라고 볼 때만 평가한다.
    """
    IN_SPEECH = {TurnState.TURN_START, TurnState.TURN_CONTINUE,
                 TurnState.TURN_CONFIRMED, TurnState.TURN_SILENCE}

    def __init__(self, asd, latest_conf, window=1.0, recent=0.5, interval=0.3,
                 on_thr=0.4, off_thr=0.0, hold=0.6, silence_clear=True):
        self.asd, self.latest_conf = asd, latest_conf
        self.window, self.recent, self.interval = window, recent, interval
        self.on_thr, self.off_thr, self.hold = on_thr, off_thr, hold
        self.silence_clear = silence_clear   # 발화 종료 후 hold 지나면 점수·상태 전부 해제
        self.speech_end = None
        self.score, self.state, self.last_seen = {}, {}, {}
        self.primary = -1
        self.in_speech = False
        self.last_tick = -float("inf")
        self.n_ticks, self.tick_cost = 0, 0.0
        self._lock = threading.Lock()

    def on_audio(self, utterance, t):
        """append_audio 직후 매 청크 호출. VAD 상태 갱신 + 주기 도래 시 평가."""
        st = utterance.turn_state
        if st in self.IN_SPEECH:
            self.in_speech = True
        elif st in (TurnState.TURN_END, TurnState.TURN_REJECTED, TurnState.IDLE):
            if self.in_speech and st != TurnState.IDLE:
                self.tick(t)                       # 발화 끝 직전 창으로 마지막 평가
                self.speech_end = t
            self.in_speech = False
            if st == TurnState.TURN_REJECTED:      # 가짜 발화 → 전부 끔
                with self._lock:
                    self.state = {k: False for k in self.state}
        if self.in_speech and t - self.last_tick >= self.interval:
            self.tick(t)

    def tick(self, t):
        self.last_tick = t
        t0 = time.perf_counter()
        res = asd_patches.evaluate_frames(self.asd, t - self.window, t)
        self.tick_cost += time.perf_counter() - t0
        self.n_ticks += 1
        if not res:
            return
        with self._lock:
            for tid, (timeline, scores, valid) in res.items():
                m = valid & (timeline >= t - self.recent)
                if not m.any():
                    m = valid
                if not m.any():
                    continue
                sc = float(scores[m].mean())
                self.score[tid] = sc
                self.latest_conf[tid] = sc
                self.last_seen[tid] = t
                self.state[tid] = (sc >= self.off_thr) if self.state.get(tid) else (sc >= self.on_thr)
            speaking = [k for k, v in self.state.items() if v]
            self.primary = max(speaking, key=lambda k: self.score.get(k, -9)) if speaking else -1

    def level(self, tid, now):
        with self._lock:
            if not self.state.get(tid):
                return None
            if now - self.last_seen.get(tid, -float("inf")) > self.hold:
                self.state[tid] = False
                return None
            return 'primary' if tid == self.primary else 'secondary'

    def cleanup(self, now):
        with self._lock:
            for tid in [k for k, v in self.state.items()
                        if v and now - self.last_seen.get(k, -float("inf")) > self.hold]:
                self.state[tid] = False
            # 침묵 확정: VAD 종료 후 hold 가 지나면 아무도 말하지 않는 것으로 본다
            if (self.silence_clear and not self.in_speech and self.speech_end is not None
                    and now - self.speech_end > self.hold):
                for tid in list(self.state):
                    self.state[tid] = False
                    self.latest_conf[tid] = None
                self.speech_end = None

    def summary(self):
        return (f"ticks={self.n_ticks} 평균 evaluate_frames 비용="
                f"{(self.tick_cost / self.n_ticks * 1000) if self.n_ticks else 0:.1f}ms")


# ── 공간 기반 유지 (ID 흔들림 → 깜빡임 완화) ─────────────
def _iou(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)
    iw, ih = max(0, x2 - x1), max(0, y2 - y1)
    inter = iw * ih
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


class RegionHold:
    """
    '말하는 중'으로 판정된 얼굴의 위치(bbox)를 기억해, hold 초 동안
    같은 위치에 있는 얼굴을 계속 '말하는 중'으로 본다.
    track_id 가 바뀌어도 위치가 겹치면 하이라이트가 유지된다.
    hold<=0 이면 비활성(원래 동작).
    """
    def __init__(self, hold_sec, iou_thr=0.3):
        self.hold = hold_sec
        self.iou_thr = iou_thr
        self.slots = []  # {bbox, until, conf, level}

    def stamp(self, bbox, conf, level, now):
        if self.hold <= 0:
            return
        for s in self.slots:
            if _iou(s["bbox"], bbox) >= self.iou_thr:
                s.update(bbox=bbox, until=now + self.hold, conf=conf, level=level)
                return
        self.slots.append(dict(bbox=bbox, until=now + self.hold, conf=conf, level=level))

    def query(self, bbox, now):
        """(level, conf) 반환. 없으면 (None, None)."""
        best = None
        best_iou = self.iou_thr
        for s in self.slots:
            if s["until"] < now:
                continue
            i = _iou(s["bbox"], bbox)
            if i >= best_iou:
                best_iou, best = i, s
        if best is None:
            return None, None
        return best["level"], best["conf"]

    def cleanup(self, now):
        self.slots = [s for s in self.slots if s["until"] >= now]


def write_run_snapshot(args):
    """실행 시점 판정값을 `{tag}_run.json` 으로 남긴다. eval_session.py 가 평가 시점 config 대신 이것을 읽어
    on/off_thr·hold 를 결과에 적는다 (evaluation.md §3 결정 7). run_pipeline.write_run_snapshot 과 같은 틀이고,
    `mode` 는 None 으로 두어 fps 가 본 수치(run_asd 경로)로 집계되게 한다 (결정 9). 프레임 루프 밖에서 한 번만 쓴다."""
    import datetime as _dt
    import json as _json
    import subprocess as _sp
    try:
        commit = _sp.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                         cwd=_ROOT).stdout.strip() or None
    except OSError:
        commit = None
    asd_cfg = dict(CFG)
    # CLI 로 덮어쓴 값을 실제 사용값으로 반영한다
    asd_cfg.update({"on_thr": args.on_thr, "off_thr": args.off_thr, "eval_window": args.eval_window,
                    "eval_recent": args.eval_recent, "eval_interval": args.eval_interval,
                    "min_face_px": args.min_face, "region_hold": args.hold,
                    "speaking_threshold": args.speaking_threshold, "judge": args.judge, "patch": args.patch,
                    "silence_clear": not args.no_silence_clear})
    snap = {"tag": args.tag, "mode": None, "source": str(args.source),
            "started": _dt.datetime.now().isoformat(timespec="seconds"),
            "commit": commit, "argv": sys.argv[1:], "config": {"asd": asd_cfg}}
    path = os.path.join(args.outdir, f"{args.tag}_run.json")
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(snap, f, ensure_ascii=False, indent=2, default=str)


def build_asd(model_dir, voiceprint_name, patch="all"):
    applied = []
    if patch != "none":
        applied = asd_patches.apply(resample=patch in ("all", "resample"),
                                    crop=patch in ("all", "crop"))
    print(f"[패치] {', '.join(applied) if applied else '없음 (원래 동작)'}")
    face = {"type": "inspireface"}
    turn = {"type": "silero-vad", "model_dir": model_dir, "abs_amplitude_threshold": 0.01}
    spk = {"type": "LR-ASD-ONNX", "model_dir": model_dir}
    if voiceprint_name:
        spk["voiceprint_model_name"] = voiceprint_name
    asd = ASDDetectorFactory(
        face_detector=face, turn_detector=turn, speaker_detector=spk
    ).create()
    if asd is None:
        raise RuntimeError("ASD 인스턴스 생성 실패 — 모델 경로/구성 확인")
    return asd


def draw_overlay(frame, profile, level, conf, ignored=False):
    r = profile.face_rectangle
    x, y, w, h = int(r.x), int(r.y), int(r.width), int(r.height)
    if ignored:
        color = COLOR_SMALL
    else:
        color = COLOR_SPEAKING if level == 'primary' else (
            COLOR_SPEAKING_2 if level == 'secondary' else COLOR_SILENT)
    cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
    hp = profile.head_pose
    tag = f"ID{profile.id}"
    if conf is not None:
        tag += f" c={conf:.2f}"
    if level:
        tag += f" {level}"
    tag += f" yaw={hp.yaw:+.0f}"
    (tw, th), bl = cv2.getTextSize(tag, FONT, 0.5, 1)
    cv2.rectangle(frame, (x, y - th - bl - 4), (x + tw, y), (0, 0, 0), -1)
    cv2.putText(frame, tag, (x, y - 4), FONT, 0.5, (255, 255, 255), 1, cv2.LINE_AA)


class FpsStats:
    def __init__(self):
        self.times = []

    def add(self, dt):
        if dt > 0:
            self.times.append(dt)

    def summary(self):
        if not self.times:
            return dict(frames=0, mean=0, min=0, max=0, p50=0, p05=0)
        fps = np.array([1.0 / t for t in self.times])
        return dict(
            frames=len(fps),
            mean=float(fps.mean()),
            min=float(fps.min()),
            max=float(fps.max()),
            p50=float(np.percentile(fps, 50)),
            p05=float(np.percentile(fps, 5)),
        )


def csv_writer(path):
    f = open(path, "w", newline="")
    w = csv.writer(f)
    w.writerow([
        "timestamp", "frame_idx", "track_id",
        "bbox_x", "bbox_y", "bbox_w", "bbox_h",
        "is_speaking", "confidence", "fps",
        "speaking_level", "yaw", "pitch", "roll",
    ])
    return f, w


def handle_utterance(asd, utterance, chunk_time, tracker, latest_conf, confirmed_flag, thr):
    """데모(video_asd_demo)에서 검증된 evaluate 흐름. 점수 thr 이상만 화자로 인정."""
    st = utterance.turn_state

    def gated(scores):
        # 문턱값 미만은 0 으로 눌러 '화자 아님' 처리
        return {tid: (s if s >= thr else 0.0) for tid, s in scores.items()}

    if st == TurnState.TURN_CONFIRMED:
        dur = utterance.duration_seconds()
        raw = asd.evaluate(chunk_time - dur, chunk_time)
        if raw:
            for tid, s in raw.items():
                latest_conf[tid] = s
            scores = gated(raw)
            if any(s > 0 for s in scores.values()):
                tracker.set_persistent(scores)
                confirmed_flag[0] = True
            else:
                confirmed_flag[0] = False
        else:
            confirmed_flag[0] = False
    elif st == TurnState.TURN_END:
        if confirmed_flag[0]:
            tracker.clear_persistent()
        dur = utterance.duration_seconds()
        core = dur - EVAL_PREFIX_TRIM_SEC - EVAL_SUFFIX_TRIM_SEC
        if core >= EVAL_MIN_CORE_SEC:
            end = chunk_time - EVAL_SUFFIX_TRIM_SEC
            start = end - core
        else:
            end = chunk_time
            start = end - dur
        raw = asd.evaluate(start, end)
        if raw:
            for tid, s in raw.items():
                latest_conf[tid] = s
            scores = gated(raw)
            if not confirmed_flag[0]:
                tracker.update_speakers(scores, chunk_time)
        confirmed_flag[0] = False


def on_audio_chunk(asd, utt, t, tracker, latest_conf, confirmed_flag, args):
    """append_audio 결과 처리. --judge 에 따라 슬라이딩 / 발화단위 판정."""
    if utt is None:
        return
    if isinstance(tracker, SlidingJudge):
        tracker.on_audio(utt, t)
    else:
        handle_utterance(asd, utt, t, tracker, latest_conf, confirmed_flag, args.speaking_threshold)


def process_faces(faces, frame, frame_idx, cur_fps, tracker, latest_conf,
                  region, wcsv, args, now, ts_out):
    """공통: 얼굴별 판정→(공간유지)→CSV 기록 + 오버레이 그리기.

    now    : 소스 시간축의 현재 시각 (persist/hold 판단용)
    ts_out : CSV timestamp 열 값 (webcam=epoch, video=미디어 초)
    """
    region.cleanup(now)
    if not faces:
        return
    for p in faces:
        r = p.face_rectangle
        bbox = (r.x, r.y, r.width, r.height)
        too_small = r.width < args.min_face
        base_level = None if too_small else tracker.level(p.id, now)
        conf = latest_conf.get(p.id)

        # 공간 기반 유지: 판정되면 위치에 도장, 아니면 위치로 조회
        if base_level in ("primary", "secondary") and not too_small:
            region.stamp(bbox, conf, base_level, now)
            level = base_level
        elif not too_small:
            hl_level, hl_conf = region.query(bbox, now)
            level = hl_level
            if hl_level is not None and conf is None:
                conf = hl_conf
        else:
            level = None

        wcsv.writerow([f"{ts_out:.3f}", frame_idx, p.id,
                       f"{r.x:.0f}", f"{r.y:.0f}", f"{r.width:.0f}", f"{r.height:.0f}",
                       int(level is not None), "" if conf is None else f"{conf:.4f}",
                       f"{cur_fps:.1f}", level or "",
                       f"{p.head_pose.yaw:.1f}", f"{p.head_pose.pitch:.1f}",
                       f"{p.head_pose.roll:.1f}"])
        draw_overlay(frame, p, level, conf, ignored=too_small)


# ── 오디오 스레드 (webcam 모드) ──
class AudioThread(threading.Thread):
    def __init__(self, asd, tracker, latest_conf, confirmed_flag, args, mic=None):
        super().__init__(daemon=True)
        self.asd, self.tracker = asd, tracker
        self.latest_conf, self.confirmed_flag = latest_conf, confirmed_flag
        self.args = args
        self.mic = mic
        self._run = True   # run() 안에서 켜면 start() 직후 stop() 호출이 무시되는 경쟁이 생긴다

    def run(self):
        import pyaudio
        pa = pyaudio.PyAudio()
        kw = dict(format=pyaudio.paInt16, channels=1, rate=AUDIO_SAMPLE_RATE,
                  input=True, frames_per_buffer=AUDIO_CHUNK_SAMPLES)
        if self.mic is not None:
            kw["input_device_index"] = self.mic
        try:
            stream = pa.open(**kw)
        except Exception as e:
            print(f"[에러] 마이크 열기 실패: {e}")
            pa.terminate()
            return
        print(f"[오디오] 마이크 시작 (rate={AUDIO_SAMPLE_RATE})")
        try:
            while self._run:
                try:
                    raw = stream.read(AUDIO_CHUNK_SAMPLES, exception_on_overflow=False)
                except Exception:
                    continue
                t = time.perf_counter()
                af = AudioFrame(data=raw, sample_rate=AUDIO_SAMPLE_RATE,
                                num_channels=1, samples_per_channel=AUDIO_CHUNK_SAMPLES)
                utt = self.asd.append_audio(af, t)
                on_audio_chunk(self.asd, utt, t, self.tracker,
                               self.latest_conf, self.confirmed_flag, self.args)
        finally:
            stream.stop_stream(); stream.close(); pa.terminate()
            print("[오디오] 마이크 종료")

    def stop(self):
        self._run = False


def extract_audio(video_path):
    cmd = ["ffmpeg", "-i", video_path, "-f", "s16le", "-acodec", "pcm_s16le",
           "-ac", "1", "-ar", str(AUDIO_SAMPLE_RATE), "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        err = proc.stderr.decode(errors="ignore")
        if "does not contain any stream" in err or "Output file is empty" in err:
            raise RuntimeError(f"오디오 트랙이 없는 영상입니다(ASD 는 오디오 필수): {video_path}")
        raise RuntimeError("ffmpeg 오디오 추출 실패:\n" + err[-800:])
    return np.frombuffer(proc.stdout, dtype=np.int16)


def run_video(args, asd, tracker, latest_conf, confirmed_flag, region, wcsv, stats):
    print(f"[비디오] 오디오 추출 중: {args.source}")
    audio = extract_audio(args.source)
    cap = cv2.VideoCapture(args.source)
    if not cap.isOpened():
        raise RuntimeError(f"비디오 열기 실패: {args.source}")
    fps_in = cap.get(cv2.CAP_PROP_FPS) or 25.0
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    writer = cv2.VideoWriter(args.video_out, cv2.VideoWriter_fourcc(*"mp4v"), fps_in, (W, H))
    print(f"[비디오] {W}x{H} @ {fps_in:.1f}fps, {total} frames")

    t0 = time.perf_counter()
    audio_cursor = 0
    frame_idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        vtime = frame_idx / fps_in
        create_time = t0 + vtime
        target = int(vtime * AUDIO_SAMPLE_RATE)
        while audio_cursor < target and audio_cursor < len(audio):
            end = min(audio_cursor + AUDIO_CHUNK_SAMPLES, len(audio))
            chunk = audio[audio_cursor:end]
            ct = t0 + audio_cursor / AUDIO_SAMPLE_RATE
            af = AudioFrame(data=chunk.tobytes(), sample_rate=AUDIO_SAMPLE_RATE,
                            num_channels=1, samples_per_channel=len(chunk))
            utt = asd.append_audio(af, ct)
            on_audio_chunk(asd, utt, ct, tracker, latest_conf, confirmed_flag, args)
            audio_cursor = end
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, _ = rgb.shape
        vf = VideoFrame(width=w, height=h, type=VideoBufferType.RGB24, data=bytes(rgb))
        ts = time.perf_counter()
        faces = asd.append_video(vf, create_time)
        dt = time.perf_counter() - ts
        stats.add(dt)
        cur_fps = 1.0 / dt if dt > 0 else 0.0
        tracker.cleanup(create_time)
        process_faces(faces, frame, frame_idx, cur_fps, tracker, latest_conf, region, wcsv, args,
                      now=create_time, ts_out=vtime)
        writer.write(frame)
        frame_idx += 1
        if frame_idx % 200 == 0 or frame_idx == total:
            el = time.perf_counter() - t0
            print(f"  {frame_idx}/{total}  proc_fps~{frame_idx/el:.1f}")
    cap.release(); writer.release()


def run_webcam(args, asd, tracker, latest_conf, confirmed_flag, region, wcsv, stats):
    audio = AudioThread(asd, tracker, latest_conf, confirmed_flag,
                        args, mic=args.microphone)
    audio.start()
    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        audio.stop()
        raise RuntimeError(f"카메라 열기 실패: {args.camera}")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.camera_width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.camera_height)
    time.sleep(1.5)
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps_out = 25.0
    writer = cv2.VideoWriter(args.video_out, cv2.VideoWriter_fourcc(*"mp4v"), fps_out, (W, H))
    print(f"[웹캠] {W}x{H}, 'q' 또는 ESC 로 종료. 최대 {args.duration or '무제한'}s")
    print(f"[설정] threshold={args.speaking_threshold} min_face={args.min_face} hold={args.hold}s")
    win = "run_asd (q=quit)"
    if not args.headless:
        cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE)
    t0 = time.perf_counter()
    frame_idx = 0
    try:
        while True:
            if args.duration and time.perf_counter() - t0 > args.duration:
                print("[웹캠] 지정 시간 도달, 종료")
                break
            ret, frame = cap.read()
            if not ret:
                continue
            create_time = time.perf_counter()
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w, _ = rgb.shape
            vf = VideoFrame(width=w, height=h, type=VideoBufferType.RGB24, data=bytes(rgb))
            ts = time.perf_counter()
            faces = asd.append_video(vf, create_time)
            dt = time.perf_counter() - ts
            stats.add(dt)
            cur_fps = 1.0 / dt if dt > 0 else 0.0
            tracker.cleanup(create_time)
            process_faces(faces, frame, frame_idx, cur_fps, tracker, latest_conf, region, wcsv, args,
                          now=create_time, ts_out=time.time())
            cv2.putText(frame, f"fps:{cur_fps:.0f}", (8, 22), FONT, 0.7, (0, 255, 255), 2)
            writer.write(frame)
            frame_idx += 1
            if not args.headless:
                cv2.imshow(win, frame)
                k = cv2.waitKey(1) & 0xFF
                if k == ord('q') or k == 27:
                    break
                if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                    break
    except KeyboardInterrupt:
        print("\n[웹캠] Ctrl+C 종료")
    finally:
        audio.stop(); audio.join(timeout=2.0)
        cap.release(); writer.release()
        if not args.headless:
            cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser(description="DeepTalk-ASD 실측 래퍼 (Task 3, 개선판)")
    ap.add_argument("--source", default="webcam",
                    help="'webcam' 또는 비디오 파일 경로 (기본: webcam)")
    ap.add_argument("--tag", default="session", help="결과 파일 접두어")
    ap.add_argument("--outdir", default=os.path.join(os.path.dirname(__file__), "results"))
    ap.add_argument("--model-dir", default=DEFAULT_CACHE, help="모델 디렉토리 (기본: 자동다운로드 캐시)")
    ap.add_argument("--voiceprint-model-name", default="wespeaker_zh_cnceleb_resnet34.onnx")
    ap.add_argument("--camera", type=int, default=0)
    ap.add_argument("--camera-width", type=int, default=640)
    ap.add_argument("--camera-height", type=int, default=480)
    ap.add_argument("--microphone", type=int, default=None)
    ap.add_argument("--duration", type=float, default=0, help="webcam 최대 녹화 초 (0=무제한)")
    ap.add_argument("--headless", action="store_true", help="화면 표시 없이 (원격/CI)")
    # ── 후처리 개선 옵션 ──
    ap.add_argument("--speaking-threshold", type=float, default=CFG["speaking_threshold"],
                    help="이 점수 이상만 '말하는 중'으로 인정 (0=원래동작, 기본 0.4)")
    ap.add_argument("--min-face", type=float, default=CFG["min_face_px"],
                    help="이 폭(px) 미만 얼굴은 하이라이트 제외 (기본 64)")
    ap.add_argument("--hold", type=float, default=CFG["region_hold"],
                    help="위치 기반 유지 초 (config asd.region_hold, 기본 0=끄기). 판정기가 꺼진 뒤에도 같은 자리를 이만큼 더 "
                         "켜 둬 평가 꼬리를 늘린다(12/1). id 끊김은 track_alias 가 맡으므로 정량 평가에서는 0")
    # ── 판정 방식 (§J.3 제안 4) ──
    ap.add_argument("--judge", choices=["sliding", "utterance"], default="sliding",
                    help="sliding=발화 중 주기적 슬라이딩 평가+히스테리시스 / utterance=원래(발화당 스칼라 1개)")
    ap.add_argument("--eval-window", type=float, default=CFG["eval_window"], help="슬라이딩 평가 창(초)")
    ap.add_argument("--eval-recent", type=float, default=CFG["eval_recent"], help="창 안에서 점수로 쓸 최근 구간(초)")
    ap.add_argument("--eval-interval", type=float, default=CFG["eval_interval"], help="평가 주기(초)")
    ap.add_argument("--on-thr", type=float, default=CFG["on_thr"], help="켜짐 임계(프레임 점수 F1 최대점)")
    ap.add_argument("--off-thr", type=float, default=CFG["off_thr"], help="꺼짐 임계(히스테리시스)")
    ap.add_argument("--no-silence-clear", action="store_true",
                    help="발화 종료 후에도 마지막 점수를 유지(원래 동작). 기본은 hold 후 해제")
    ap.add_argument("--patch", choices=["all", "resample", "crop", "none"], default="all",
                    help="§J 개선 패치 선택 (기본 all). none=원래 동작으로 A/B 비교")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    args.csv_out = os.path.join(args.outdir, f"{args.tag}.csv")
    args.video_out = os.path.join(args.outdir, f"{args.tag}.mp4")

    print(f"[설정] source={args.source} model_dir={args.model_dir}")
    print(f"[설정] threshold={args.speaking_threshold} min_face={args.min_face} hold={args.hold}s")
    asd = build_asd(args.model_dir, args.voiceprint_model_name, args.patch)
    latest_conf = defaultdict(lambda: None)
    if args.judge == "sliding":
        tracker = SlidingJudge(asd, latest_conf, window=args.eval_window, recent=args.eval_recent,
                               interval=args.eval_interval, on_thr=args.on_thr, off_thr=args.off_thr,
                               hold=CFG["judge_hold"], silence_clear=not args.no_silence_clear)
        print(f"[판정] sliding window={args.eval_window}s recent={args.eval_recent}s "
              f"interval={args.eval_interval}s on/off={args.on_thr}/{args.off_thr} judge_hold={CFG['judge_hold']}s")
    else:
        tracker = SpeakingStateTracker()
        print(f"[판정] utterance (원래 방식) threshold={args.speaking_threshold}")
    region = RegionHold(args.hold)
    if args.hold > 0:
        print(f"[경고] 위치 기반 유지 --hold {args.hold}s 켜짐: 판정기가 꺼진 뒤에도 그만큼 더 켜져 평가 꼬리가 길어진다 "
              f"(12/1 실측 +0.8초 → 오경보 44.9→31.8%). 정량 평가 CSV 는 0 으로 만든다.")
    confirmed_flag = [False]
    stats = FpsStats()
    fcsv, wcsv = csv_writer(args.csv_out)
    write_run_snapshot(args)

    try:
        if args.source == "webcam":
            run_webcam(args, asd, tracker, latest_conf, confirmed_flag, region, wcsv, stats)
        else:
            run_video(args, asd, tracker, latest_conf, confirmed_flag, region, wcsv, stats)
    finally:
        fcsv.close()

    s = stats.summary()
    if isinstance(tracker, SlidingJudge):
        print(f"[판정] {tracker.summary()}")
    print("\n================ fps 통계 (append_video 처리) ================")
    print(f"  측정 프레임 수 : {s['frames']}")
    print(f"  평균 fps       : {s['mean']:.1f}")
    print(f"  최소 fps       : {s['min']:.1f}")
    print(f"  최대 fps       : {s['max']:.1f}")
    print(f"  중앙값(p50)    : {s['p50']:.1f}")
    print(f"  하위5%(p05)    : {s['p05']:.1f}   <- 최악 구간")
    print(f"  CSV  : {args.csv_out}")
    print(f"  영상 : {args.video_out}")
    with open(os.path.join(args.outdir, f"{args.tag}_fps.txt"), "w") as f:
        f.write(f"frames={s['frames']} mean={s['mean']:.1f} min={s['min']:.1f} "
                f"max={s['max']:.1f} p50={s['p50']:.1f} p05={s['p05']:.1f}\n")


if __name__ == "__main__":
    main()
