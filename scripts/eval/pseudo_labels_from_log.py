#!/usr/bin/env python3
"""
pseudo_labels_from_log.py — 정답 라벨이 아직 없을 때, 라이브 실행 로그의 자막(STT 구간 + 파이프라인이 붙인 색)으로
임시 라벨을 만든다. 10/9 리허설 때 근사치(오경보 32%)를 낸 방법을 스크립트로 옮긴 것.

  python scripts/eval/pseudo_labels_from_log.py --tag demo_video2
  # → data/labels/demo_video2.pseudo.csv  (+ 색 배정 통계 출력)

원리
  - `[자막 수신] {...}` 줄에서 자막의 t_start/t_end/text 를 얻는다 (세션 시각, CSV 와 같은 0 초).
  - 뒤따르는 `[매칭] {...}` 줄의 captions 에서 같은 text 에 붙은 color 를 찾는다.
  - `[화자 감지] track_id=N / color=#..` 로 색 → 트랙, 예측 CSV 의 좌석 자동 생성으로 트랙 → 좌석.
한계 (정식 수치로 쓰지 말 것)
  - 자막 경계는 STT 문장 단위라 실제 발화 시작보다 늦거나 이르다 → 지연 수치는 신뢰 불가, 오경보는 과대 추정 가능.
  - 색은 ASD 판정에서 왔으므로 "ASD 가 맞았는지" 를 검증하지 못한다. 무색 자막은 라벨에서 빠진다.
  - 평가 스크립트 개발·배선 확인용이다. 정식 라벨은 docs/evaluation.md §1 대로 Audacity 로 만든다.
"""
import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_session import ROOT, assign_seats, auto_seats, load_config, load_pred, write_label_csv, write_seats  # noqa: E402

DETECT_RE = re.compile(r'\[화자 감지\] track_id=(\d+) / color=(#[0-9A-Fa-f]{6})')


def parse_log(path):
    """로그 → (자막 목록[{t_start,t_end,text,color}], 색→트랙)."""
    color_to_track = {}
    captions = []
    pending = defaultdict(list)       # text → 아직 색이 안 붙은 자막 인덱스
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.rstrip('\n')
            m = DETECT_RE.search(line)
            if m:
                color_to_track.setdefault(m.group(2).upper(), int(m.group(1)))
                continue
            if line.startswith('[자막 수신] '):
                cap = json.loads(line[len('[자막 수신] '):])
                cap['color'] = None
                captions.append(cap)
                pending[cap['text']].append(len(captions) - 1)
                continue
            if line.startswith('[매칭] '):
                state = json.loads(line[len('[매칭] '):])
                for shown in state.get('captions', []):
                    color = shown.get('color')
                    if not color or not pending.get(shown.get('text')):
                        continue
                    idx = pending[shown['text']][0]
                    captions[idx]['color'] = color.upper()
                    pending[shown['text']].pop(0)
    return captions, color_to_track


def track_to_seat(pred_path, width, height):
    pred, _, _ = load_pred(pred_path)
    seats = auto_seats(pred, width, height)
    assign_seats(pred, seats, width, height)
    votes = defaultdict(Counter)
    for r in pred:
        if r['seat']:
            votes[r['track_id']][r['seat']] += 1
    return {track: c.most_common(1)[0][0] for track, c in votes.items()}, seats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tag', required=True, help='scripts/results/{tag}.log 와 {tag}.csv 를 읽는다')
    ap.add_argument('--results', default=str(ROOT / 'scripts' / 'results'))
    ap.add_argument('--out', default=None, help='기본 data/labels/{tag}.pseudo.csv')
    ap.add_argument('--config', default=str(ROOT / 'config.yaml'))
    a = ap.parse_args(argv)

    config = load_config(a.config)
    width, height = int(config['live']['camera_width']), int(config['live']['camera_height'])
    results = Path(a.results)
    log_path, pred_path = results / f'{a.tag}.log', results / f'{a.tag}.csv'
    captions, color_to_track = parse_log(log_path)
    t2s, seats = track_to_seat(pred_path, width, height)

    out = Path(a.out) if a.out else ROOT / 'data' / 'labels' / f'{a.tag}.pseudo.csv'
    out.parent.mkdir(parents=True, exist_ok=True)
    seats_path = out.with_name(f'{a.tag}.pseudo_seats.csv')
    write_seats(seats, seats_path)

    rows, uncolored, unmapped = [], 0, 0
    per_seat = Counter()
    for cap in captions:
        if cap['color'] is None:
            uncolored += 1
            continue
        track = color_to_track.get(cap['color'])
        seat = t2s.get(track) if track is not None else None
        if seat is None:
            unmapped += 1
            continue
        rows.append({'t_start': cap['t_start'], 't_end': cap['t_end'], 'speaker': seat, 'note': ''})
        per_seat[seat] += 1
    rows.sort(key=lambda r: r['t_start'])
    write_label_csv(rows, out)

    print(f'[임시 라벨] 자막 {len(captions)}개 → 좌석 라벨 {len(rows)}개 '
          f'(무색 {uncolored}, 색→좌석 실패 {unmapped}) · 좌석별 {dict(sorted(per_seat.items()))}')
    print(f'  색→트랙 {color_to_track} · 트랙→좌석 {dict(sorted(t2s.items()))}')
    print(f'  → {out}\n  → {seats_path}')
    print('  주의: STT 문장 경계 기준 임시 라벨. 지연 수치는 쓰지 말고, 배선 확인과 오경보 상한 참고용.')


if __name__ == '__main__':
    main()
