"""lookahead_csv.py — 예측 CSV 의 판정(is_speaking·confidence·speaking_level)을 Δ초 앞당긴 파생 CSV 를 만든다 (2026-12-01 상민).

제품 경로의 판정 앞당김(run_pipeline --judge-lookahead / config pipeline.judge_lookahead_s, src/pipeline/delay.py)을
평가 CSV 에 모사한다: 방 모드는 화면에 T 프레임을 그리면서 테두리는 T+Δ 시각의 안정화기 상태를 쓴다.
파일 모드(run_asd.py)에는 표시 지연이 없으므로, 정식 CSV 의 각 행(트랙·시각 t)에 같은 트랙의 t+Δ 행 판정을 끼워 넣어 같은 효과를 낸다.
점수·박스·자세 등 다른 열은 원래 행 그대로. 출력은 `{입력 stem}_la{Δ×100:03d}.csv` (예: `file_1201_t1_cut154_la050.csv`) 와
원본 `_run.json` 을 복사하고 `lookahead_s` 를 적은 `..._run.json`. eval_session.py 는 이 파생 CSV 를 그대로 평가한다.

  python scripts/eval/lookahead_csv.py scripts/results/file_1201_t1_cut154.csv --lookahead 0.5

모사의 한계: 제품에서는 t+Δ 의 이벤트가 D−Δ 안에 도착해야 한다(3인 계산 0.3~0.5초, D=1.0·Δ=0.5 면 빠듯). 이 도구는 항상 도착한 것으로 본다(상한).
t+Δ 에 같은 트랙 행이 없으면(끝부분·일시적 미검출) 직전 행의 판정을 유지한다(제품의 stale 0.8초 유지에 해당).
"""
import argparse
import bisect
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_session import sidecar  # noqa: E402

SHIFTED = ('is_speaking', 'confidence', 'speaking_level')
GAP_TOL_S = 0.2   # t+Δ 뒤 이만큼 안에 같은 트랙 행이 있어야 '그 시각의 판정' 으로 본다


def shift_rows(rows, lookahead_s, gap_tol_s=GAP_TOL_S):
    """rows: DictReader 행(문자열) 리스트. 같은 track_id 의 t+Δ 행 판정을 끼워 넣은 새 행 리스트를 돌려준다."""
    by_track = defaultdict(list)
    for i, r in enumerate(rows):
        by_track[r['track_id']].append((float(r['timestamp']), i))
    out = []
    for r in rows:
        t = float(r['timestamp'])
        seq = by_track[r['track_id']]
        times = [ts for ts, _ in seq]
        target = t + lookahead_s
        k = bisect.bisect_left(times, target - 1e-6)
        if k < len(seq) and times[k] - target <= gap_tol_s:
            src = rows[seq[k][1]]              # t+Δ 시각(또는 그 직후 첫 행)의 판정
        else:
            src = rows[seq[min(k, len(seq)) - 1][1]]   # 끝부분·미검출 구간: 직전 행 판정 유지
        new = dict(r)
        for col in SHIFTED:
            new[col] = src[col]
        out.append(new)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('pred', help='정식 예측 CSV (run_asd.py 출력, _cutNNN 포함 가능)')
    ap.add_argument('--lookahead', type=float, required=True, help='앞당김 Δ (초). 제품 config pipeline.judge_lookahead_s 와 같은 값')
    ap.add_argument('--out', default=None, help='출력 CSV (기본 {pred}_la{Δ×100:03d}.csv)')
    args = ap.parse_args(argv)
    if not 0 < args.lookahead <= 5:
        ap.error('--lookahead 는 0 초과 5 이하의 초여야 합니다.')
    pred = Path(args.pred)
    if re.search(r'_la\d+$', pred.stem):
        ap.error('이미 앞당긴 파생 CSV 입니다. 정식 CSV 를 주세요.')
    out = Path(args.out) if args.out else pred.with_name(f'{pred.stem}_la{round(args.lookahead * 100):03d}.csv')
    with open(pred, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    missing = [c for c in SHIFTED + ('timestamp', 'track_id') if c not in fields]
    if missing:
        ap.error(f'CSV 에 열이 없습니다: {missing}')
    shifted = shift_rows(rows, args.lookahead)
    with open(out, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(shifted)
    changed = sum(a['is_speaking'] != b['is_speaking'] for a, b in zip(rows, shifted))
    run_src = sidecar(pred, '_run.json')
    if run_src is not None:
        snap = json.loads(run_src.read_text(encoding='utf-8'))
        snap.update({'derived_from': pred.name, 'lookahead_s': args.lookahead, 'derived_by': 'scripts/eval/lookahead_csv.py',
                     'base_run_json': run_src.name})
        snap.setdefault('config', {}).setdefault('pipeline', {})['judge_lookahead_s'] = args.lookahead
        out.with_name(out.stem + '_run.json').write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'{out}  행 {len(shifted)}개, is_speaking 바뀐 행 {changed}개 (Δ={args.lookahead:g}s)'
          + ('' if run_src else '  [경고] 원본 _run.json 없음 → 평가 시 현재 config 로 기록됨'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
