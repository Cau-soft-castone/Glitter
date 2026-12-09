#!/usr/bin/env python
"""caption_latency.py — 자막(CLOVA) 도착 지연을 잰다 (도전과제 7.1 보조 지표, experiments.md §12·§16-3).

  python scripts/eval/caption_latency.py --captions scripts/results/<tag>_captions.jsonl \
      [--labels data/labels/<영상>.csv] [--label-offset 0] [--display-delay 1.0] [--log scripts/results/<tag>.log]
  # → scripts/results/<tag>_caption_latency.json

정의 (자막 하나당, 세션 시작 기준 초)
  문장 끝 기준   d_end   = t_received − t_end        CLOVA 가 "문장이 여기서 끝났다" 고 한 시각부터 텍스트 도착까지
  말 시작 기준   d_start = t_received − t_start      그 조각의 첫 음절부터 도착까지 (조각 길이가 더해진다)
  라벨 끝 기준   d_label = t_received − label_end    사람 라벨(가장 많이 겹치는 발화 구간)의 끝부터 도착까지. --labels 가 있을 때만
  끝 시각 편차   bias    = t_end − label_end          CLOVA 끝 시각이 사람 기준보다 얼마나 빠른가 (음수 = 빠름, §12-5)
  화면 기준      max(d_end − D, 0)                    표시 지연 D 초(방 모드 1.0)를 켠 화면에서 자막이 그 문장 끝 프레임보다 늦는 시간

t_received 는 자막 jsonl 의 필드다 (run_pipeline 라이브 루프가 벽시계 perf_counter−origin 으로 찍는다, 11/29 요청).
그 필드가 없는 옛 기록은 --log 의 `[진행] N초` 줄 사이에 끼인 `[자막 수신]` 위치로 추정한다(해상도 ±0.5초, 결과에 estimated=true).
파일 모드(--source 영상) 기록은 미디어 시간이 벽시계보다 빨리 흘러 이 지연에 의미가 없다. 실시간 실행 기록만 쓴다.
수치(표시 지연 기본값)는 config.yaml pipeline.display_delay_s 에서 읽는다.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_session import load_config, load_labels  # noqa: E402

PROGRESS_RE = re.compile(r'^\[진행\]\s*([0-9.]+)초')
CAPTION_RE = re.compile(r'^\[자막 수신\]\s*(\{.*\})\s*$')


def read_captions(path):
    rows = []
    with open(path, encoding='utf-8') as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            for key in ('t_start', 't_end'):
                if not isinstance(row.get(key), (int, float)):
                    raise ValueError(f'{path} {i}행: {key} 가 없거나 숫자가 아님')
            if row['t_end'] < row['t_start']:
                raise ValueError(f'{path} {i}행: t_end < t_start')
            rows.append(row)
    return rows


def arrivals_from_log(path):
    """`[진행] N초` 줄 사이의 `[자막 수신]` 줄에 도착 시각을 추정해 붙인다.

    앞·뒤 진행 줄의 가운데 값(둘 다 있으면), 한쪽만 있으면 그 값. 반환: [(caption_dict, t_received_est)].
    """
    items = []            # (kind, value) kind: 'p' 진행 초, 'c' 자막 dict
    with open(path, encoding='utf-8') as f:
        for line in f:
            m = PROGRESS_RE.match(line)
            if m:
                items.append(('p', float(m.group(1))))
                continue
            m = CAPTION_RE.match(line.rstrip('\n'))
            if m:
                items.append(('c', json.loads(m.group(1))))
    out = []
    for idx, (kind, value) in enumerate(items):
        if kind != 'c':
            continue
        before = next((v for k, v in reversed(items[:idx]) if k == 'p'), None)
        after = next((v for k, v in items[idx+1:] if k == 'p'), None)
        if before is None and after is None:
            continue
        est = (before + after) / 2 if (before is not None and after is not None) else (before if before is not None else after)
        out.append((value, est))
    return out


def attach_arrivals(captions, log_path):
    """t_received 가 없는 자막에 로그 추정값을 (t_start, t_end) 로 짝지어 붙인다. 반환: 추정으로 채운 개수."""
    missing = [c for c in captions if not isinstance(c.get('t_received'), (int, float))]
    if not missing:
        return 0
    if log_path is None:
        raise SystemExit(f'자막 {len(missing)}개에 t_received 가 없습니다. 옛 기록이면 --log <실행 로그> 로 추정합니다 (±0.5초).')
    est = {(round(c['t_start'], 3), round(c['t_end'], 3)): t for c, t in arrivals_from_log(log_path)}
    filled = 0
    for c in missing:
        t = est.get((round(c['t_start'], 3), round(c['t_end'], 3)))
        if t is not None:
            c['t_received'] = t
            c['estimated'] = True
            filled += 1
    return filled


def best_label(caption, labels):
    """자막 구간과 가장 많이 겹치는 발화 라벨(speaker 있음, 길이 > 0). 없으면 None."""
    best, best_ov = None, 0.0
    for r in labels:
        if not r['speaker'] or r['t_end'] <= r['t_start']:
            continue
        ov = min(caption['t_end'], r['t_end']) - max(caption['t_start'], r['t_start'])
        if ov > best_ov:
            best, best_ov = r, ov
    return best


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(values):
    values = [v for v in values if v is not None]
    if not values:
        return {'n': 0}
    return {'n': len(values), 'p50': round(statistics.median(values), 3), 'p90': round(_pct(values, 0.9), 3),
            'max': round(max(values), 3), 'min': round(min(values), 3)}


def measure(captions, labels=None, display_delay=0.0):
    per = []
    for c in captions:
        if not isinstance(c.get('t_received'), (int, float)):
            continue
        row = {'text': c.get('text', ''), 't_start': c['t_start'], 't_end': c['t_end'], 't_received': c['t_received'],
               'estimated': bool(c.get('estimated', False)),
               'd_end': round(c['t_received'] - c['t_end'], 3), 'd_start': round(c['t_received'] - c['t_start'], 3)}
        row['on_screen'] = round(max(row['d_end'] - display_delay, 0.0), 3)
        if labels:
            lab = best_label(c, labels)
            if lab is not None:
                row['label_speaker'] = lab['speaker']
                row['d_label'] = round(c['t_received'] - lab['t_end'], 3)
                row['bias_end'] = round(c['t_end'] - lab['t_end'], 3)
        per.append(row)
    result = {
        'n_captions': len(captions), 'n_measured': len(per),
        'n_estimated': sum(1 for r in per if r['estimated']),
        'display_delay_s': display_delay,
        'd_end': summarize([r['d_end'] for r in per]),
        'd_start': summarize([r['d_start'] for r in per]),
        'on_screen': summarize([r['on_screen'] for r in per]),
        'per_caption': per,
    }
    if labels:
        result['d_label'] = summarize([r.get('d_label') for r in per])
        result['bias_end'] = summarize([r.get('bias_end') for r in per])
        result['n_unmatched'] = sum(1 for r in per if 'd_label' not in r)
    return result


def _fmt(s):
    if not s or s.get('n', 0) == 0:
        return 'n=0'
    return f"p50 {s['p50']:+.2f} · p90 {s['p90']:+.2f} · max {s['max']:+.2f}초 (n={s['n']})"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--captions', required=True, help='자막 jsonl (run_pipeline 의 {tag}_captions.jsonl)')
    ap.add_argument('--labels', help='사람 라벨 CSV(4열) 또는 Audacity .txt. 있으면 라벨 끝 기준도 낸다')
    ap.add_argument('--label-offset', type=float, default=0.0, help='라벨 시각 + 이 값 = 세션 시각 (초)')
    ap.add_argument('--log', help='t_received 가 없는 옛 기록용: [진행]/[자막 수신] 줄로 도착 시각 추정 (±0.5초)')
    ap.add_argument('--display-delay', type=float, help='화면 기준 지연 계산에 쓰는 표시 지연 D (기본 config pipeline.display_delay_s)')
    ap.add_argument('--out', help='결과 JSON (기본 {captions}_caption_latency.json)')
    ap.add_argument('--config', default=str(ROOT / 'config.yaml'))
    args = ap.parse_args(argv)

    config = load_config(args.config)
    display_delay = args.display_delay if args.display_delay is not None else float(config.get('pipeline', {}).get('display_delay_s') or 0.0)
    captions = read_captions(args.captions)
    filled = attach_arrivals(captions, args.log)
    labels = load_labels(args.labels, args.label_offset) if args.labels else None
    result = measure(captions, labels, display_delay)
    result['captions_file'] = str(args.captions)
    result['labels_file'] = str(args.labels) if args.labels else None

    tag = Path(args.captions).name.replace('_captions.jsonl', '').replace('.jsonl', '')
    note = f' · 로그 추정 {filled}개(±0.5초)' if filled else ''
    print(f"[{tag}] 자막 {result['n_captions']}개 · 측정 {result['n_measured']}개{note}")
    print(f"  문장 끝 → 도착    {_fmt(result['d_end'])}")
    print(f"  말 시작 → 도착    {_fmt(result['d_start'])}")
    if labels:
        print(f"  라벨 끝 → 도착    {_fmt(result.get('d_label'))}   (매칭 안 된 자막 {result.get('n_unmatched', 0)}개)")
        print(f"  CLOVA 끝 − 라벨 끝 {_fmt(result.get('bias_end'))}   (음수 = CLOVA 가 빠름)")
    print(f"  화면 기준 (D={display_delay:.1f}) {_fmt(result['on_screen'])}   max(문장 끝 지연 − D, 0)")
    out = Path(args.out) if args.out else Path(args.captions).with_name(f'{tag}_caption_latency.json')
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f"  결과           {out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
