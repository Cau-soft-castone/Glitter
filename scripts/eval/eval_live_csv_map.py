#!/usr/bin/env python3
"""
eval_live_csv_map.py — run_asd.py 가 남긴 CSV(실제 라이브 경로 출력)를 AVA GT 와 IoU 매칭해 공식 AP 계산.

eval_ava_map.py 가 "모델 잠재력"(GT 박스 크롭, 프레임별 점수)을 재는 것이라면,
이 스크립트는 "우리가 실제로 쓰는 경로"(InspireFace 검출·추적 → 발화단위 evaluate → 유지 점수)를 잰다.
따라서 절대값은 낮게 나오며, 패치 전/후 같은 조건 간 상대 비교용이다.

  python eval_live_csv_map.py --csv results/avaseg_patch_all.csv \
      --gt-csv <val>/1j20qq1JyX4-activespeaker.csv --offset 900 --fps 29.97 \
      --width 600 --height 480 --eval-script get_ava_active_speaker_performance.py
"""
import csv, sys, argparse, subprocess, os
from collections import defaultdict

MISSING = -5.0   # 매칭 실패/점수 없음 → 최저 점수


def iou(a, b):
    ax1, ay1, ax2, ay2 = a; bx1, by1, bx2, by2 = b
    iw = max(0, min(ax2, bx2) - max(ax1, bx1)); ih = max(0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    ua = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / ua if ua > 0 else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True); ap.add_argument("--gt-csv", required=True)
    ap.add_argument("--offset", type=float, default=900.0,
                    help="래퍼 frame 0 의 GT 타임스탬프(초). ffmpeg -c copy 로 자르면 키프레임까지 "
                         "앞당겨지므로 ffprobe 첫 패킷 pts 만큼 빼야 한다 (예: 900-3.136=896.864)")
    ap.add_argument("--fps", type=float, default=29.97); ap.add_argument("--width", type=int, default=600)
    ap.add_argument("--height", type=int, default=480); ap.add_argument("--iou", type=float, default=0.25,
                    help="InspireFace 박스는 AVA GT 박스(이마 포함)보다 작아 IoU 가 0.3~0.45 에 머문다. "
                         "중심점 포함 조건과 함께 0.25 기본")
    ap.add_argument("--eval-script", default=None); ap.add_argument("--out-dir", default=None)
    ap.add_argument("--matched-only", action="store_true",
                    help="라이브 경로가 박스를 낸 GT 행만으로 AP 계산(검출 실패 효과 제외, 패치 비교에 민감)")
    a = ap.parse_args()

    # 래퍼 CSV → 프레임별 [(bbox_norm, score)]
    by_frame = defaultdict(list)
    for r in csv.DictReader(open(a.csv)):
        x, y, w, h = (float(r[k]) for k in ("bbox_x", "bbox_y", "bbox_w", "bbox_h"))
        box = (x / a.width, y / a.height, (x + w) / a.width, (y + h) / a.height)
        s = float(r["confidence"]) if r["confidence"] != "" else MISSING
        by_frame[int(r["frame_idx"])].append((box, s))
    if not by_frame:
        sys.exit("래퍼 CSV 가 비어 있음")
    max_frame = max(by_frame)
    t_end = a.offset + max_frame / a.fps

    gt = [r for r in csv.reader(open(a.gt_csv)) if r and a.offset <= float(r[1]) <= t_end]
    out_dir = a.out_dir or os.path.splitext(a.csv)[0] + "_ava"
    os.makedirs(out_dir, exist_ok=True)
    gt_p, pr_p = os.path.join(out_dir, "gt.csv"), os.path.join(out_dir, "pred.csv")
    matched = 0
    with open(gt_p, "w", newline="") as fg, open(pr_p, "w", newline="") as fp:
        wg, wp = csv.writer(fg), csv.writer(fp)
        for r in gt:
            fi = int(round((float(r[1]) - a.offset) * a.fps))
            gbox = tuple(float(v) for v in r[2:6])
            best, best_iou = MISSING, a.iou
            for df in (0, -1, 1):                       # 인접 프레임까지 허용
                for box, s in by_frame.get(fi + df, []):
                    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                    if not (gbox[0] <= cx <= gbox[2] and gbox[1] <= cy <= gbox[3]):
                        continue                        # 래퍼 박스 중심이 GT 박스 안에 있어야 함
                    v = iou(gbox, box)
                    if v >= best_iou:
                        best_iou, best = v, s
            if best != MISSING:
                matched += 1
            elif a.matched_only:
                continue
            wg.writerow(r)
            wp.writerow(r[:6] + ["SPEAKING_AUDIBLE", r[7], f"{best:.4f}"])
    print(f"[match] GT rows={len(gt)}  IoU>={a.iou} 매칭={matched} ({matched/len(gt):.1%})  "
          f"래퍼 프레임={len(by_frame)}")
    if a.eval_script:
        res = subprocess.run([sys.executable, a.eval_script, "-g", gt_p, "-p", pr_p],
                             capture_output=True, text=True)
        print(res.stdout.strip() or res.stderr.strip()[-500:])


if __name__ == "__main__":
    main()
