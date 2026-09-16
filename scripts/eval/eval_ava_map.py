#!/usr/bin/env python3
"""
eval_ava_map.py — DeepTalk-ASD(LR-ASD ONNX) 로 AVA-ActiveSpeaker mAP 계산 가능성 검증 스크립트

DeepTalk-ASD 패키지 자체에는 평가 코드가 없다(추론 전용, evaluate() 는 발화구간당
track별 스칼라 1개만 반환). 반면 리포에 동봉된 LR_ASD_ONNX/demo_onnx.py 는
"프레임별 점수"를 뽑는 경로를 제공한다. mAP 는 프레임별 점수가 있어야 계산되므로
이 스크립트는 그 경로를 사용해 AVA 공식 포맷 예측 CSV 를 만들고,
ActivityNet 공식 평가 스크립트(get_ava_active_speaker_performance.py)로 mAP 를 낸다.

파이프라인:
  AVA GT CSV(엔티티별 얼굴박스+라벨) → 박스 크롭(112 gray) + 오디오 MFCC
  → LR-ASD ONNX(visual/audio frontend + av backend) 다시간 슬라이딩 추론
  → 프레임별 점수 → AVA 예측 CSV(GT 와 1:1, 박스 동일, label=SPEAKING_AUDIBLE, score)
  → 공식 mAP

사용 예:
  python eval_ava_map.py \
      --video 1j20qq1JyX4.mp4 \
      --gt-csv ava_activespeaker_val_v1.0/1j20qq1JyX4-activespeaker.csv \
      --model-dir ~/.cache/deeptalk_asd \
      --out-dir results/ava_1j20 \
      --eval-script get_ava_active_speaker_performance.py \
      --max-entities 30
"""
import os
import csv
import sys
import math
import time
import argparse
import subprocess
from collections import defaultdict, OrderedDict

import numpy as np
import cv2
import onnxruntime as ort
import python_speech_features
from scipy.io import wavfile

GT_COLS = ["video_id", "ts", "x1", "y1", "x2", "y2", "label", "entity_id"]


# ── GT 로딩 ────────────────────────────────────────────
def load_gt(path):
    """AVA activespeaker CSV → entity_id 별 행 목록(원본 문자열 보존)."""
    entities = OrderedDict()
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if not row:
                continue
            rec = dict(zip(GT_COLS, row))
            rec["ts_f"] = float(rec["ts"])
            rec["box"] = tuple(float(rec[k]) for k in ("x1", "y1", "x2", "y2"))
            entities.setdefault(rec["entity_id"], []).append(rec)
    for eid in entities:
        entities[eid].sort(key=lambda r: r["ts_f"])
    return entities


# ── 오디오 ─────────────────────────────────────────────
def extract_audio(video, out_wav):
    if os.path.exists(out_wav):
        return out_wav
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", video,
           "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", out_wav]
    subprocess.run(cmd, check=True)
    return out_wav


def mfcc_slice(audio, sr, t_start, t_end, num_video_frames):
    """[t_start, t_end) 구간 MFCC → (4*N, 13) 로 맞춤."""
    a0 = max(0, int(t_start * sr))
    a1 = min(len(audio), int(t_end * sr))
    chunk = audio[a0:a1]
    if len(chunk) < int(0.05 * sr):
        chunk = np.pad(chunk, (0, int(0.05 * sr) - len(chunk)), "constant")
    feat = python_speech_features.mfcc(chunk, sr, numcep=13,
                                       winlen=0.025, winstep=0.010)
    target = num_video_frames * 4
    if feat.shape[0] < target:
        feat = np.pad(feat, ((0, target - feat.shape[0]), (0, 0)), "wrap")
    return feat[:target, :].astype(np.float32)


# ── 얼굴 크롭 ──────────────────────────────────────────
def crop_face(frame, box, crop_scale, mode, anchor="center"):
    """정규화 박스 → 112x112 gray. mode=talknet 은 TalkNet/LR-ASD 데모식 확장 크롭."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box[0] * w, box[1] * h, box[2] * w, box[3] * h
    if mode == "plain":
        xa, ya = max(0, int(x1)), max(0, int(y1))
        xb, yb = min(w, int(x2)), min(h, int(y2))
        if xb - xa < 2 or yb - ya < 2:
            return None
        face = frame[ya:yb, xa:xb]
    else:  # talknet
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        bs = max(x2 - x1, y2 - y1) / 2
        if bs < 1:
            return None
        bsi = int(bs * (1 + 2 * crop_scale)) + 1
        pad = np.pad(frame, ((bsi, bsi), (bsi, bsi), (0, 0)),
                     "constant", constant_values=110)
        my, mx = cy + bsi, cx + bsi
        face = pad[int(my - bs):int(my + bs * (1 + 2 * crop_scale)),
                   int(mx - bs * (1 + crop_scale)):int(mx + bs * (1 + crop_scale))]
        if face.size == 0:
            return None
    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (224, 224))
    if anchor == "mouth":
        return gray[112:224, 56:168]  # lrasd_onnx._extract_mouth_image fallback (cy=168)
    return gray[56:168, 56:168]  # demo_onnx.py 와 동일한 중앙 crop


def collect_crops(video, entities, crop_scale, crop_mode, verbose=True, frame_scale=1.0,
                  anchor="center"):
    """비디오 1회 순차 디코딩으로 모든 GT 행의 얼굴 크롭 수집."""
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    by_frame = defaultdict(list)
    for eid, rows in entities.items():
        for i, r in enumerate(rows):
            by_frame[int(round(r["ts_f"] * fps))].append((eid, i, r["box"]))
    if not by_frame:
        return {}, fps
    f_start, f_end = min(by_frame), max(by_frame)
    if verbose:
        print(f"[crop] fps={fps:.3f} frames={total:.0f} "
              f"needed frames {f_start}..{f_end} ({len(by_frame)} frames, "
              f"{sum(len(v) for v in by_frame.values())} boxes)")
    crops = {eid: [None] * len(rows) for eid, rows in entities.items()}
    cap.set(cv2.CAP_PROP_POS_FRAMES, f_start)
    idx, t0, got = f_start, time.time(), 0
    while idx <= f_end:
        ok, frame = cap.read()
        if not ok:
            break
        if idx in by_frame:
            if frame_scale != 1.0:
                fh, fw = frame.shape[:2]
                interp = cv2.INTER_AREA if frame_scale < 1 else cv2.INTER_CUBIC
                frame = cv2.resize(frame, (max(2, int(fw * frame_scale)),
                                           max(2, int(fh * frame_scale))),
                                   interpolation=interp)
            for eid, i, box in by_frame[idx]:
                c = crop_face(frame, box, crop_scale, crop_mode, anchor)
                if c is not None:
                    crops[eid][i] = c
                    got += 1
        idx += 1
        if verbose and idx % 5000 == 0:
            print(f"  ... frame {idx}/{f_end} ({time.time()-t0:.0f}s)")
    cap.release()
    if verbose:
        print(f"[crop] {got} crops in {time.time()-t0:.0f}s")
    return crops, fps


# ── ONNX 추론 ──────────────────────────────────────────
class LRASDOnnx:
    def __init__(self, model_dir):
        d = os.path.expanduser(model_dir)
        p = ["CPUExecutionProvider"]
        self.a = ort.InferenceSession(os.path.join(d, "audio_frontend.onnx"), providers=p)
        self.v = ort.InferenceSession(os.path.join(d, "visual_frontend.onnx"), providers=p)
        self.b = ort.InferenceSession(os.path.join(d, "av_backend.onnx"), providers=p)

    def once(self, audio_feat, video_feat):
        ae = self.a.run(None, {"audio_feature": audio_feat[None, ...]})[0]
        ve = self.v.run(None, {"visual_feature": video_feat[None, ...]})[0]
        return self.b.run(None, {"audio_embed": ae, "visual_embed": ve})[0]

    def multi_duration(self, audio_feat, video_feat, duration_set):
        """demo_onnx.run_multi_duration 과 동일 로직. 단, 출력 길이를 N 으로 고정."""
        n = video_feat.shape[0]
        all_scores = []
        for dur in duration_set:
            vstep, astep = dur * 25, dur * 100
            scores = []
            for i in range(int(math.ceil(n / vstep))):
                vc = video_feat[i * vstep:(i + 1) * vstep]
                ac = audio_feat[i * astep:(i + 1) * astep]
                if vc.shape[0] == 0:
                    continue
                target = vc.shape[0] * 4
                if ac.shape[0] < target:
                    ac = np.pad(ac, ((0, target - ac.shape[0]), (0, 0)), "wrap")
                ac = ac[:target, :]
                scores.extend(self.once(ac, vc).tolist())
            if len(scores) >= n:
                all_scores.append(scores[:n])
        if not all_scores:
            return np.zeros(n, dtype=float)
        return np.mean(np.array(all_scores), axis=0)


# ── 메인 ───────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--gt-csv", required=True)
    ap.add_argument("--model-dir", default="~/.cache/deeptalk_asd")
    ap.add_argument("--out-dir", default="results/ava_eval")
    ap.add_argument("--eval-script", default=None,
                    help="ActivityNet get_ava_active_speaker_performance.py 경로")
    ap.add_argument("--max-entities", type=int, default=0, help="0=전체")
    ap.add_argument("--min-frames", type=int, default=2)
    ap.add_argument("--crop-scale", type=float, default=0.40)
    ap.add_argument("--crop-mode", choices=["talknet", "plain"], default="talknet")
    ap.add_argument("--crop-anchor", choices=["center", "mouth"], default="center",
                    help="112 crop 중심. center=(112,112) 학습 관례 / "
                         "mouth=(112,168) 라이브 경로 _extract_mouth_image 의 fallback 위치")
    ap.add_argument("--frame-scale", type=float, default=1.0,
                    help="크롭 전에 프레임을 리스케일. <1 = 저해상도 카메라 모의, "
                         ">1 = 사후 업스케일(보간) 효과 측정")
    ap.add_argument("--duration-set", default="1,1,1,2,2,2,3,3,4,5,6")
    ap.add_argument("--emulate-live-fps", type=float, default=0,
                    help="라이브 경로 모의: 이 fps 카메라 타임라인에 lrasd_onnx.append_video 의 "
                         "'간격>=1/25초면 보관' 규칙을 적용해 남은 프레임만 25fps 시퀀스로 간주"
                         "(오디오도 모델처럼 n_kept/25 초로 잘림). 0=끔")
    ap.add_argument("--align", choices=["rows", "25fps"], default="25fps",
                    help="rows=GT 행 수를 그대로 25fps 로 간주(TalkNet 관례). "
                         "25fps=엔티티 구간을 실제 25fps 타임라인으로 재샘플 후 "
                         "점수를 GT 타임스탬프로 되돌림(29.97fps 영상 정합 보정)")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    duration_set = [int(x) for x in args.duration_set.split(",")]

    entities = load_gt(args.gt_csv)
    print(f"[gt] entities={len(entities)} boxes={sum(len(v) for v in entities.values())}")
    if args.max_entities:
        keep = list(entities)[:args.max_entities]
        entities = OrderedDict((k, entities[k]) for k in keep)
        print(f"[gt] subset → entities={len(entities)} "
              f"boxes={sum(len(v) for v in entities.values())}")

    wav = os.path.join(args.out_dir, "audio16k.wav")
    extract_audio(args.video, wav)
    sr, audio = wavfile.read(wav)
    print(f"[audio] sr={sr} len={len(audio)/sr:.1f}s")

    crops, fps = collect_crops(args.video, entities, args.crop_scale, args.crop_mode,
                               frame_scale=args.frame_scale, anchor=args.crop_anchor)

    model = LRASDOnnx(args.model_dir)
    gt_out = os.path.join(args.out_dir, "gt_subset.csv")
    pred_out = os.path.join(args.out_dir, "predictions.csv")
    fg, fp = open(gt_out, "w", newline=""), open(pred_out, "w", newline="")
    wg, wp = csv.writer(fg), csv.writer(fp)

    t0, n_rows, n_ent, skipped = time.time(), 0, 0, 0
    for eid, rows in entities.items():
        seq = crops[eid]
        if sum(c is not None for c in seq) < args.min_frames:
            skipped += 1
            continue
        # 누락 크롭은 직전/이후 유효 크롭으로 채움(길이 = GT 행 수 유지)
        last = next(c for c in seq if c is not None)
        filled = []
        for c in seq:
            if c is None:
                c = last
            last = c
            filled.append(c)
        ts = np.array([r["ts_f"] for r in rows])
        if args.emulate_live_fps > 0:
            cam = ts[0] + np.arange(int(round((ts[-1] - ts[0]) * args.emulate_live_fps)) + 1) \
                  / args.emulate_live_fps
            kept, last = [], -np.inf
            for t in cam:                       # lrasd_onnx.append_video 규칙 그대로
                if t - last < 1.0 / 25:
                    continue
                kept.append(t); last = t
            kept = np.array(kept)
            pick = np.abs(kept[:, None] - ts[None, :]).argmin(axis=1)
            vf = np.array([filled[i] for i in pick], dtype=np.float32)
            # 모델은 프레임 수/25 를 길이로 보고 오디오를 앞에서부터 그만큼만 사용
            af = mfcc_slice(audio, sr, ts[0], ts[0] + len(kept) / 25.0, len(kept))
            sk = model.multi_duration(af, vf, duration_set)
            back = np.abs(ts[:, None] - kept[None, :]).argmin(axis=1)
            scores = sk[back]
        elif args.align == "rows":
            vf = np.array(filled, dtype=np.float32)
            af = mfcc_slice(audio, sr, ts[0], ts[-1] + 1.0 / 25, len(rows))
            scores = model.multi_duration(af, vf, duration_set)
        else:
            # 엔티티 구간을 실제 25fps 타임라인으로 재샘플(영상 fps 무관하게 정합)
            m = max(2, int(round((ts[-1] - ts[0]) * 25)) + 1)
            timeline = ts[0] + np.arange(m) / 25.0
            pick = np.abs(timeline[:, None] - ts[None, :]).argmin(axis=1)
            vf = np.array([filled[i] for i in pick], dtype=np.float32)
            af = mfcc_slice(audio, sr, ts[0], ts[0] + m / 25.0, m)
            s25 = model.multi_duration(af, vf, duration_set)
            back = np.abs(ts[:, None] - timeline[None, :]).argmin(axis=1)
            scores = s25[back]
        for r, s in zip(rows, scores):
            wg.writerow([r["video_id"], r["ts"], r["x1"], r["y1"],
                         r["x2"], r["y2"], r["label"], r["entity_id"]])
            wp.writerow([r["video_id"], r["ts"], r["x1"], r["y1"], r["x2"], r["y2"],
                         "SPEAKING_AUDIBLE", r["entity_id"], f"{float(s):.4f}"])
            n_rows += 1
        n_ent += 1
        if n_ent % 25 == 0:
            print(f"  [asd] {n_ent} entities, {n_rows} rows, {time.time()-t0:.0f}s")
    fg.close(); fp.close()
    dt = time.time() - t0
    print(f"[asd] done: entities={n_ent} (skipped={skipped}) rows={n_rows} "
          f"in {dt:.0f}s ({n_rows/max(dt,1e-9):.1f} rows/s)")
    print(f"[out] {gt_out}\n[out] {pred_out}")

    if args.eval_script:
        print("\n[eval] ActivityNet 공식 스크립트 실행")
        r = subprocess.run([sys.executable, args.eval_script,
                            "-g", gt_out, "-p", pred_out],
                           capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())


if __name__ == "__main__":
    main()
