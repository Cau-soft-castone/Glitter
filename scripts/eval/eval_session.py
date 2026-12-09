#!/usr/bin/env python3
"""
eval_session.py — 자체 촬영 영상 한 편의 예측 CSV 와 구간 라벨을 포개서 NFR-01~03 을 한 번에 계산한다.

  python scripts/eval/eval_session.py \
      --pred scripts/results/20261027_3p_t2.csv \
      --labels data/labels/20261027_3p_t2.csv \
      --seats  data/labels/20261027_3p_t2_seats.csv        # 또는 --seats auto
  # → scripts/results/20261027_3p_t2_eval.json

정의는 docs/evaluation.md §3 결정 1·2·6·7, 입력 포맷은 docs/evaluation.md §2 결정 1~4 를 따른다.
  - 변환기: 구간 라벨(좌석 A~F) + 좌석 박스 → 예측 박스마다 좌석을 붙이고 프레임별 정답을 만든다 (AVA 형식).
  - mAP:    공식 ActivityNet 스크립트(scripts/eval/third_party) 에 정답·예측을 넘긴다. 점수는 confidence.
  - 오경보율: 켜진 (프레임, 좌석) 쌍 중 정답상 발화 중이 아닌 쌍의 비율. 라벨 경계 ±tolerance 는 세지 않는다.
    병기: 소등 꼬리(같은 좌석 라벨 끝 뒤 eval.tail_grace_s 초) 를 경계 유예처럼 뺀 `false_alarm_excl_tail` (evaluation.md §3 결정 10, 11/18).
  - 표시 지연: 라벨 시작 → 그 좌석이 처음 켜진 프레임. 직전 발화에서 켜진 채 이어진 것은 제외, 끝까지 안 켜지면 미검출.
  - 미검출률: 좌석별로 얼굴 박스가 없는 프레임 비율 (mAP 가 못 잡는 검출 실패).
수치(경계 유예·hold 등)는 config.yaml eval/asd 절에서 읽는다. 코드에 상수를 박지 않는다.

시간축
  - 파일 모드 CSV 는 timestamp 가 미디어 초, 웹캠 모드는 epoch 초다. epoch 면 첫 프레임을 0 으로 옮긴다 (--t0 로 지정 가능).
  - 라벨은 라벨러가 연 오디오의 0 초 기준이다. 화면 녹화처럼 CSV 와 시작이 다르면 --label-offset 으로 맞춘다
    (라벨 시각 + offset = CSV 세션 시각).
  - Audacity 내보내기(.txt, start<TAB>end<TAB>name, name 은 `A` 또는 `A/laugh` 또는 `/laugh`)를 --labels 에 바로 줄 수 있다.
    그 경우 같은 이름의 4열 CSV 를 data/labels/ 규칙대로 옆에 써 둔다.
"""
import argparse
import csv
import hashlib
import json
import re
import os
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
EVAL_SCRIPT = Path(__file__).resolve().parent / 'third_party' / 'get_ava_active_speaker_performance.py'
MISSING_SCORE = -5.0          # confidence 빈칸 → 최저 점수 (eval_live_csv_map.py 와 동일)
EPOCH_THRESHOLD = 1e9         # timestamp 가 이보다 크면 epoch 초로 본다
SEAT_NAMES = 'ABCDEF'
LABEL_HEADER = ['t_start', 't_end', 'speaker', 'note']


# ----------------------------------------------------------------------------- 입력
def load_config(path=ROOT / 'config.yaml'):
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f)


def read_audacity_labels(path):
    """Audacity Export Labels (start<TAB>end<TAB>name) → 4열 dict 목록. name = `A` | `A/laugh` | `/laugh`."""
    rows = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('\\'):     # Audacity 는 주파수 보조행을 `\` 로 시작해 넣는다
                continue
            parts = line.split('\t')
            if len(parts) < 3:
                raise ValueError(f'Audacity 라벨 형식이 아님: {line!r}')
            name = parts[2].strip()
            speaker, _, note = name.partition('/')
            rows.append({'t_start': float(parts[0]), 't_end': float(parts[1]),
                         'speaker': speaker.strip().upper(), 'note': note.strip()})
    return rows


def read_label_csv(path):
    rows = []
    with open(path, encoding='utf-8', newline='') as f:
        reader = csv.DictReader(f)
        missing = [c for c in LABEL_HEADER if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f'라벨 CSV 열 누락 {missing}: {path}')
        for r in reader:
            rows.append({'t_start': float(r['t_start']), 't_end': float(r['t_end']),
                         'speaker': (r['speaker'] or '').strip().upper(), 'note': (r['note'] or '').strip()})
    return rows


def write_label_csv(rows, path):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(LABEL_HEADER)
        for r in rows:
            w.writerow([f"{r['t_start']:.2f}", f"{r['t_end']:.2f}", r['speaker'], r['note']])


def load_labels(path, offset=0.0):
    """라벨 파일(.csv 또는 Audacity .txt) → 세션 시각으로 옮긴 행 목록. 검증 포함."""
    path = Path(path)
    rows = read_audacity_labels(path) if path.suffix.lower() == '.txt' else read_label_csv(path)
    for i, r in enumerate(rows):
        if r['t_end'] < r['t_start']:
            raise ValueError(f'라벨 {i+1}행: t_end < t_start ({r})')
        if r['speaker'] and r['speaker'] not in SEAT_NAMES:
            raise ValueError(f'라벨 {i+1}행: speaker 는 A~F 또는 빈칸이어야 함 ({r})')
        if not r['speaker'] and not r['note']:
            raise ValueError(f'라벨 {i+1}행: speaker 와 note 가 둘 다 비어 있음 ({r})')
        r['t_start'] += offset
        r['t_end'] += offset
    return rows


def load_pred(path, t0=None):
    """예측 CSV → 행 목록(세션 시각 t 추가). 반환: rows, t0, is_epoch."""
    rows = []
    with open(path, encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            rows.append({
                'timestamp': float(r['timestamp']), 'frame_idx': int(r['frame_idx']), 'track_id': int(r['track_id']),
                'x': float(r['bbox_x']), 'y': float(r['bbox_y']), 'w': float(r['bbox_w']), 'h': float(r['bbox_h']),
                'on': r['is_speaking'] == '1',
                'score': float(r['confidence']) if r['confidence'] != '' else None,
                'fps': float(r['fps']) if r.get('fps') else None,
            })
    if not rows:
        raise ValueError(f'예측 CSV 가 비어 있음: {path}')
    is_epoch = rows[0]['timestamp'] > EPOCH_THRESHOLD
    if t0 is None:
        t0 = min(r['timestamp'] for r in rows) if is_epoch else 0.0
    for r in rows:
        r['t'] = r['timestamp'] - t0
    return rows, t0, is_epoch


def read_seats(path):
    seats = {}
    with open(path, encoding='utf-8', newline='') as f:
        for r in csv.DictReader(f):
            seats[r['seat'].strip().upper()] = tuple(float(r[k]) for k in ('x1', 'y1', 'x2', 'y2'))
    if not seats:
        raise ValueError(f'좌석 파일이 비어 있음: {path}')
    return seats


def auto_seats(pred_rows, width, height, first_frames=100, scale=2.0):
    """예측 CSV 첫 N 프레임의 트랙별 평균 박스 → 왼쪽부터 A, B, C… (evaluation.md §2 결정 3)."""
    first = min(r['frame_idx'] for r in pred_rows)
    acc = defaultdict(list)
    for r in pred_rows:
        if r['frame_idx'] < first + first_frames:
            acc[r['track_id']].append(r)
    centers = []
    for track, rs in acc.items():
        cx = sum(r['x'] + r['w'] / 2 for r in rs) / len(rs)
        cy = sum(r['y'] + r['h'] / 2 for r in rs) / len(rs)
        w = sum(r['w'] for r in rs) / len(rs)
        h = sum(r['h'] for r in rs) / len(rs)
        centers.append((cx, cy, w, h, track))
    centers.sort()
    if len(centers) > len(SEAT_NAMES):
        raise ValueError(f'첫 {first_frames}프레임에 트랙이 {len(centers)}개 — 좌석은 6개까지. --seats 파일로 지정')
    seats = {}
    for name, (cx, cy, w, h, _) in zip(SEAT_NAMES, centers):
        hw, hh = w * scale / 2, h * scale / 2
        seats[name] = (max(0.0, (cx - hw) / width), max(0.0, (cy - hh) / height),
                       min(1.0, (cx + hw) / width), min(1.0, (cy + hh) / height))
    # 겹치면 경계를 중간에서 자른다 (중심점 포함 판정이 유일해야 한다)
    names = list(seats)
    for a, b in zip(names, names[1:]):
        ax1, ay1, ax2, ay2 = seats[a]
        bx1, by1, bx2, by2 = seats[b]
        if ax2 > bx1:
            mid = (ax2 + bx1) / 2
            seats[a] = (ax1, ay1, mid, ay2)
            seats[b] = (mid, by1, bx2, by2)
    return seats


def write_seats(seats, path):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f)
        w.writerow(['seat', 'x1', 'y1', 'x2', 'y2'])
        for name, box in seats.items():
            w.writerow([name] + [f'{v:.4f}' for v in box])


# ----------------------------------------------------------------------------- 변환기
def assign_seats(pred_rows, seats, width, height):
    """예측 박스 중심점이 들어가는 좌석을 붙인다. 어디에도 안 들어가면 seat=None (배경 얼굴)."""
    for r in pred_rows:
        cx, cy = (r['x'] + r['w'] / 2) / width, (r['y'] + r['h'] / 2) / height
        r['seat'] = None
        for name, (x1, y1, x2, y2) in seats.items():
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                r['seat'] = name
                break
    return pred_rows


def speech_intervals(labels):
    """좌석별 발화 구간(note 빈 행만). 태그 행은 (tag, speaker, start, end) 로 따로."""
    speech = defaultdict(list)
    tags = []
    for r in labels:
        if r['note']:
            tags.append((r['note'], r['speaker'], r['t_start'], r['t_end']))
        else:
            speech[r['speaker']].append((r['t_start'], r['t_end']))
    for v in speech.values():
        v.sort()
    return speech, tags


EPS = 1e-6   # 프레임 시각이 라벨 경계와 같을 때 부동소수 오차로 결과가 갈리지 않게


def is_speaking(intervals, t):
    return any(s - EPS <= t <= e + EPS for s, e in intervals)


def near_boundary(intervals, t, tol):
    return any(abs(t - s) <= tol + EPS or abs(t - e) <= tol + EPS for s, e in intervals)


def dedupe_per_frame(rows):
    """같은 프레임에 같은 좌석 박스가 둘이면(트랙 교체 겹침) 켜진 것 > 점수 높은 것 > 큰 박스 하나만 남긴다."""
    best = {}
    for r in rows:
        key = (r['frame_idx'], r['seat'])
        rank = (r['on'], r['score'] if r['score'] is not None else MISSING_SCORE, r['w'] * r['h'])
        if key not in best or rank > best[key][0]:
            best[key] = (rank, r)
    return [v[1] for v in best.values()]


# ----------------------------------------------------------------------------- 지표
def in_tail(intervals, t, grace):
    """같은 좌석 라벨이 끝난 뒤 grace 초 안인가 (소등 꼬리)."""
    return any(e < t <= e + grace + EPS for _, e in intervals)


def false_alarm(rows, speech, tol, tail_grace=0.0):
    """결정 1. 켜진 (프레임, 좌석) 쌍 중 정답상 발화 아님 비율. 경계 ±tol 제외. 원인별 분해 포함.

    결정 10 (11/18): 본 수치는 정의대로 두고, 같은 좌석 라벨 끝 뒤 tail_grace 초 안의 오표시(소등 꼬리)를
    경계 유예처럼 분자·분모에서 함께 뺀 `false_alarm_excl_tail` 을 병기한다. 꼬리는 4.4절 "깜빡이지 않는다" 를
    위해 둔 유지 시간(VAD 무음 0.5초 + stale 0.8초)이라 엉뚱한 사람 표시와 성격이 다르다.
    """
    on_total = on_false = 0
    nobody = other = 0
    tail = tail_other = tail_nobody = 0
    for r in rows:
        if not r['on']:
            continue
        own = speech.get(r['seat'], [])
        if near_boundary(own, r['t'], tol):
            continue
        on_total += 1
        if is_speaking(own, r['t']):
            continue
        on_false += 1
        other_speaking = any(is_speaking(iv, r['t']) for s, iv in speech.items() if s != r['seat'])
        is_tail = tail_grace > 0 and in_tail(own, r['t'], tail_grace)
        if other_speaking:
            other += 1
            tail_other += is_tail
        else:
            nobody += 1
            tail_nobody += is_tail
        tail += is_tail
    rate = on_false / on_total if on_total else None
    denom_excl = on_total - tail
    rate_excl = (on_false - tail) / denom_excl if denom_excl else None
    return {'false_alarm': rate, 'on_pairs': on_total, 'false_pairs': on_false,
            'false_while_other_speaking': other, 'false_while_silence': nobody,
            'tail_grace_s': tail_grace, 'false_tail': tail,
            'false_alarm_excl_tail': rate_excl, 'on_pairs_excl_tail': denom_excl,
            'false_other_excl_tail': other - tail_other, 'false_silence_excl_tail': nobody - tail_nobody}


def tag_on_rates(rows, tags, speech):
    """보조 지표. 태그 구간(웃음·기침 등)에서 누군가 켜진 프레임 비율. 그 시각에 정답 발화가 있으면 제외."""
    by_tag = defaultdict(lambda: {'frames': 0, 'frames_on': 0})
    frames = defaultdict(list)
    for r in rows:
        frames[r['frame_idx']].append(r)
    frame_t = {fi: rs[0]['t'] for fi, rs in frames.items()}
    for tag, _, s, e in tags:
        for fi, t in frame_t.items():
            if not (s <= t <= e):
                continue
            if any(is_speaking(iv, t) for iv in speech.values()):
                continue
            by_tag[tag]['frames'] += 1
            if any(r['on'] for r in frames[fi]):
                by_tag[tag]['frames_on'] += 1
    return {tag: {**v, 'on_rate': (v['frames_on'] / v['frames'] if v['frames'] else None)}
            for tag, v in by_tag.items()}


def on_segments(rows):
    """좌석별 연속 점등 구간 [(start, last_on), ...] (시각 순). flicker_stats·latency 가 같이 쓴다."""
    by_seat = defaultdict(list)
    for r in rows:
        by_seat[r['seat']].append(r)
    segs = {}
    for seat, seat_rows in by_seat.items():
        seat_rows.sort(key=lambda r: (r['t'], r['frame_idx']))
        out, start = [], None
        for r in seat_rows:
            if r['on']:
                if start is None:
                    start = r['t']
                prev = r['t']
            elif start is not None:
                out.append((start, prev))
                start = None
        if start is not None:
            out.append((start, prev))
        segs[seat] = out
    return segs


def latency(rows, speech, hold):
    """결정 2. 발화마다 라벨 시작 → 첫 점등. 라벨 시작 전 hold 안에 이미 켜져 있으면 둘로 나눈다 (12/3 보강):
    그 점등 구간이 직전 발화 중에 시작했으면 carried(이어짐, 통계 제외), 직전 발화가 끝난 뒤 침묵에서 시작했으면
    lead(선점등) 로 음수 지연(구간 시작 − 라벨 시작)을 따로 기록한다. 판정 앞당김(§17-5)은 점등을 라벨보다 먼저 만들어
    예전 규칙으로는 전부 carried 로 빠져 지연 통계가 비었다. 끝까지 없으면 miss."""
    segs = on_segments(rows)
    values, leads, per_utt = [], [], []
    carried = missed = 0
    for seat, intervals in speech.items():
        seat_segs = segs.get(seat, [])
        prev_end = float("-inf")
        for s, e in sorted(intervals):
            pre = next((seg for seg in seat_segs if seg[0] < s and seg[1] >= s - hold), None)
            if pre is not None:
                if pre[0] >= prev_end - EPS:                 # 침묵 중에 켜져 라벨 시작까지 이어짐 = 선점등(음수 지연)
                    leads.append(pre[0] - s)
                    per_utt.append({'seat': seat, 't_start': s, 't_end': e, 'status': 'lead', 'latency': round(pre[0] - s, 3)})
                else:                                        # 직전 발화에서 켜진 채 이어짐
                    carried += 1
                    per_utt.append({'seat': seat, 't_start': s, 't_end': e, 'status': 'carried'})
                prev_end = e
                continue
            first = next((seg[0] for seg in seat_segs if s <= seg[0] <= e), None)
            if first is None:
                missed += 1
                per_utt.append({'seat': seat, 't_start': s, 't_end': e, 'status': 'miss'})
            else:
                values.append(first - s)
                per_utt.append({'seat': seat, 't_start': s, 't_end': e, 'status': 'ok', 'latency': round(first - s, 3)})
            prev_end = e
    n_utt = sum(len(v) for v in speech.values())
    both = values + leads
    return {
        'latency_p50': percentile(values, 50), 'latency_p90': percentile(values, 90),
        'latency_mean': (statistics.fmean(values) if values else None),
        'n_utterances': n_utt, 'n_measured': len(values), 'n_carried': carried, 'n_missed': missed,
        'miss_rate_utterance': (missed / (n_utt - carried) if n_utt - carried else None),
        # 선점등: 라벨 시작 전에 켜져 있던 발화. lead_p50 은 얼마나 먼저 켜졌는지(초, 양수). incl_lead 는 음수 지연을 섞은 분포
        'n_lead': len(leads), 'lead_p50': (percentile([-v for v in leads], 50) if leads else None),
        'latency_incl_lead_p50': percentile(both, 50), 'latency_incl_lead_p90': percentile(both, 90),
    }, per_utt


def percentile(values, pct):
    if not values:
        return None
    v = sorted(values)
    idx = (len(v) - 1) * pct / 100
    lo, hi = int(idx // 1), int(-(-idx // 1))
    if lo == hi:
        return v[lo]
    return v[lo] + (v[hi] - v[lo]) * (idx - lo)


def detection(rows, seats):
    """미검출률. 좌석별로 박스가 있는 프레임 비율 (전체 프레임 수 = CSV 에 나온 프레임 수)."""
    frames = set(r['frame_idx'] for r in rows)
    seen = defaultdict(set)
    for r in rows:
        if r['seat']:
            seen[r['seat']].add(r['frame_idx'])
    out = {}
    for name in seats:
        out[name] = {'frames_with_box': len(seen[name]), 'miss_rate': 1 - len(seen[name]) / len(frames) if frames else None}
    return out, len(frames)


def flicker_stats(rows, max_s):
    """깜빡임 보조 지표 (4.4절 "깜빡이지 않는다", FR-11). 좌석별 연속 점등 구간을 모아 길이가 max_s 미만인 구간 수를 센다.
    소등 규칙(off_thr·hold)을 공격적으로 바꾸면 오경보는 내려가고 이 수는 올라가므로 둘을 같이 본다 (experiments.md §17)."""
    by_seat = defaultdict(list)
    for r in rows:
        by_seat[r['seat']].append(r)
    lengths = []
    for seat_rows in by_seat.values():
        seat_rows.sort(key=lambda r: (r['t'], r['frame_idx']))
        start = prev = None
        for r in seat_rows:
            if r['on']:
                if start is None:
                    start = r['t']
                prev = r['t']
            elif start is not None:
                lengths.append(r['t'] - start)
                start = prev = None
        if start is not None:                      # 끝까지 켜진 구간은 다음 프레임이 없어 마지막 켜진 시각으로 닫는다
            lengths.append(prev - start)
    return {'flicker_max_s': max_s, 'flicker_segments': sum(1 for v in lengths if v < max_s - EPS),
            'on_segments': len(lengths), 'on_segment_p50': percentile(lengths, 50)}


def write_ava(rows, speech, width, height, out_dir, video_id):
    """프레임별 정답·예측을 AVA 형식으로. 박스는 동일하므로 IoU 매칭은 항상 성공한다."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    gt_p, pr_p = out_dir / 'gt.csv', out_dir / 'pred.csv'
    with open(gt_p, 'w', newline='') as fg, open(pr_p, 'w', newline='') as fp:
        wg, wp = csv.writer(fg), csv.writer(fp)
        for r in sorted(rows, key=lambda r: (r['frame_idx'], r['seat'])):
            ts = f"{r['t']:.3f}"
            box = [f"{r['x']/width:.4f}", f"{r['y']/height:.4f}", f"{(r['x']+r['w'])/width:.4f}", f"{(r['y']+r['h'])/height:.4f}"]
            label = 'SPEAKING_AUDIBLE' if is_speaking(speech.get(r['seat'], []), r['t']) else 'NOT_SPEAKING'
            score = r['score'] if r['score'] is not None else MISSING_SCORE
            wg.writerow([video_id, ts, *box, label, r['seat']])
            wp.writerow([video_id, ts, *box, 'SPEAKING_AUDIBLE', r['seat'], f'{score:.4f}'])
    return gt_p, pr_p


def run_ava_map(gt_p, pr_p, script=EVAL_SCRIPT):
    res = subprocess.run([sys.executable, str(script), '-g', str(gt_p), '-p', str(pr_p)],
                         capture_output=True, text=True)
    text = (res.stdout + res.stderr).strip()
    ap = None
    for tok in text.replace('=', ' ').replace(':', ' ').split():
        try:
            ap = float(tok)
        except ValueError:
            continue
    return ap, text


def sidecar(pred_path, suffix):
    """예측 CSV 옆의 보조 파일(`_fps.txt`, `_run.json`). `file_1106_t1_v_cut154.csv` 처럼 잘라 낸 CSV 나
    `..._la050.csv` 처럼 판정을 앞당긴 파생 CSV(lookahead_csv.py)는 원본 태그(`file_1106_t1_v`) 의 보조 파일을 쓴다.
    파생 CSV 가 자기 이름의 보조 파일(`..._la050_run.json`)을 가지면 그것이 우선. 없으면 None."""
    pred_path = Path(pred_path)
    stems = [pred_path.stem]
    base = re.sub(r'(_cut\d+|_la\d+)+$', '', pred_path.stem)
    if base != pred_path.stem:
        stems.append(base)
    for stem in stems:
        cand = pred_path.with_name(stem + suffix)
        if cand.exists():
            return cand
    return None


def read_run_snapshot(pred_path):
    """`run_pipeline.py` 가 실행 시점에 남긴 `{tag}_run.json` (결정 7). 없으면 None."""
    path = sidecar(pred_path, '_run.json')
    if path is None:
        return None, None
    return json.loads(path.read_text(encoding='utf-8')), path


def read_fps_summary(path):
    path = Path(path) if path else None
    if path is None or not path.exists():
        return {}
    out = {}
    for tok in path.read_text(encoding='utf-8').split():
        k, _, v = tok.partition('=')
        if _:
            out[k] = float(v)
    return {'fps_mean': out.get('mean'), 'fps_p05': out.get('p05'), 'fps_p50': out.get('p50'), 'fps_frames': out.get('frames')}


def git_commit():
    try:
        return subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        h.update(f.read())
    return h.hexdigest()


def n_persons_from_name(name):
    for part in name.split('_'):
        if part.endswith('p') and part[:-1].isdigit():
            return int(part[:-1])
    return None


# ----------------------------------------------------------------------------- 전체
def evaluate(pred_path, labels_path, seats_arg, config, *, width, height, label_offset=0.0, t0=None,
             out_json=None, ava_dir=None, write_converted_labels=True):
    pred_path, labels_path = Path(pred_path), Path(labels_path)
    cfg_eval = config['eval']
    # 판정값(on/off_thr, hold …)은 평가 시점 config 가 아니라 실행 시점 스냅샷을 우선한다 (결정 7, 11/18)
    run_snap, run_snap_path = read_run_snapshot(pred_path)
    if run_snap and isinstance(run_snap.get('config', {}).get('asd'), dict):
        cfg_asd = run_snap['config']['asd']
        asd_source = f'run snapshot {run_snap_path.name}' + (' (manual)' if run_snap.get('manual') else '')
    else:
        cfg_asd = config['asd']
        asd_source = 'eval-time config.yaml (run snapshot 없음 — 실행 때 값과 다를 수 있음)'
    tol = float(cfg_eval['boundary_tolerance_s'])
    tail_grace = float(cfg_eval.get('tail_grace_s', 0.0))
    hold = float(cfg_asd['hold'])
    min_face = float(cfg_asd['min_face_px'])

    labels = load_labels(labels_path, offset=label_offset)
    if labels_path.suffix.lower() == '.txt' and write_converted_labels:
        converted = labels_path.with_suffix('.csv')
        write_label_csv(load_labels(labels_path), converted)     # offset 없이, 라벨러 시각 그대로 저장
        print(f'[라벨] Audacity → {converted}')
    pred, t0, is_epoch = load_pred(pred_path, t0)

    if seats_arg == 'auto':
        seats = auto_seats(pred, width, height)
        seats_path = labels_path.with_name(labels_path.stem + '_seats.csv')
        if not seats_path.exists():
            write_seats(seats, seats_path)
            print(f'[좌석] 자동 생성 → {seats_path}')
    else:
        seats_path = Path(seats_arg)
        seats = read_seats(seats_path)
    label_seats = {r['speaker'] for r in labels if r['speaker']}
    unknown = label_seats - set(seats)
    if unknown:
        raise ValueError(f'라벨에 있는 좌석 {sorted(unknown)} 이 좌석 파일에 없음 (좌석: {sorted(seats)})')

    assign_seats(pred, seats, width, height)
    n_background = sum(1 for r in pred if r['seat'] is None)
    rows = [r for r in pred if r['seat'] is not None]
    rows = dedupe_per_frame(rows)
    small = sum(1 for r in rows if r['w'] < min_face)
    speech, tags = speech_intervals(labels)

    fa = false_alarm(rows, speech, tol, tail_grace)
    lat, per_utt = latency(rows, speech, hold)
    det, n_frames = detection(rows, seats)
    tag_rates = tag_on_rates(rows, tags, speech)
    fl = flicker_stats(rows, float(cfg_eval.get('flicker_max_s', 0.5)))

    ava_dir = Path(ava_dir) if ava_dir else pred_path.with_name(pred_path.stem + '_ava')
    gt_p, pr_p = write_ava(rows, speech, width, height, ava_dir, pred_path.stem)
    ap, ap_text = run_ava_map(gt_p, pr_p)

    label_span = (min(r['t_start'] for r in labels), max(r['t_end'] for r in labels)) if labels else (None, None)
    pred_span = (min(r['t'] for r in rows), max(r['t'] for r in rows))
    result = {
        'video': pred_path.stem,
        'n_persons': n_persons_from_name(pred_path.stem) or len(seats),
        'commit': git_commit(),
        'pred_csv': str(pred_path), 'labels': str(labels_path), 'seats': str(seats_path),
        'labels_sha256': sha256(labels_path),
        'time_base': {'csv_is_epoch': is_epoch, 't0': t0, 'label_offset': label_offset,
                      'label_span': label_span, 'pred_span': pred_span},
        'frame_size': [width, height],
        'counts': {'frames': n_frames, 'rows': len(rows), 'background_rows': n_background,
                   'rows_below_min_face': small, 'labels_speech': sum(len(v) for v in speech.values()),
                   'labels_tagged': len(tags)},
        'metrics': {
            'ap': ap,
            **{k: v for k, v in fa.items()},
            **{k: v for k, v in lat.items()},
            **fl,
            **read_fps_summary(sidecar(pred_path, '_fps.txt')),
        },
        'detection': det,
        'tag_on_rates': tag_rates,
        'per_utterance': per_utt,
        'config': {'eval': cfg_eval, 'asd': cfg_asd, 'asd_source': asd_source,
                   'run_snapshot': str(run_snap_path) if run_snap_path else None,
                   'run_mode': (run_snap or {}).get('mode'),           # file/live/relay = run_pipeline 루프 fps, None = run_asd 경로
                   'fps_file': (lambda f: f.name if f else None)(sidecar(pred_path, '_fps.txt')),
                   'pipeline_display': config.get('pipeline', {}).get('display')},
        'ava_eval_output': ap_text,
    }
    if out_json is None:
        out_json = pred_path.with_name(pred_path.stem + '_eval.json')
    Path(out_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    result['out_json'] = str(out_json)
    return result


def summarize(result):
    m = result['metrics']
    def f(v, fmt):
        return '—' if v is None else format(v, fmt)
    lines = [
        f"[{result['video']}] 인원 {result['n_persons']} · 프레임 {result['counts']['frames']} · "
        f"라벨 발화 {result['counts']['labels_speech']} · 태그 {result['counts']['labels_tagged']}",
        f"  mAP(AP)       {f(m['ap'], '.3f')}            목표 0.90",
        f"  오경보율       {f(m['false_alarm'], '.1%')}  (켜진 쌍 {m['on_pairs']}, 오표시 {m['false_pairs']}: "
        f"타인 발화 중 {m['false_while_other_speaking']} / 침묵 {m['false_while_silence']})   목표 10%",
        f"  ├ 소등 꼬리 제외  {f(m.get('false_alarm_excl_tail'), '.1%')}  (라벨 끝 뒤 {m.get('tail_grace_s', 0):.1f}초 안 {m.get('false_tail', 0)}쌍 제외 → "
        f"켜진 쌍 {m.get('on_pairs_excl_tail')}, 타인 발화 중 {m.get('false_other_excl_tail')} / 침묵 {m.get('false_silence_excl_tail')})   결정 10 병기",
        f"  표시 지연      p50 {f(m['latency_p50'], '.2f')}s · p90 {f(m['latency_p90'], '.2f')}s  "
        f"(측정 {m['n_measured']} / 선점등 {m.get('n_lead', 0)} / 이어짐 {m['n_carried']} / 미검출 {m['n_missed']})   목표 p90 0.50s",
        f"  ├ 선점등 포함   p50 {f(m.get('latency_incl_lead_p50'), '.2f')}s · p90 {f(m.get('latency_incl_lead_p90'), '.2f')}s  "
        f"(라벨 시작 전 점등 {m.get('n_lead', 0)}개를 음수 지연으로 섞음, 먼저 켜진 정도 p50 {f(m.get('lead_p50'), '.2f')}s)",
        f"  깜빡임         {m.get('flicker_max_s', 0.5):.1f}초 미만 점등 {m.get('flicker_segments', '—')}개 "
        f"(점등 구간 {m.get('on_segments', '—')}개, 길이 p50 {f(m.get('on_segment_p50'), '.2f')}s)   4.4절 보조 지표",
        f"  처리 속도      mean {f(m.get('fps_mean'), '.1f')} · p05 {f(m.get('fps_p05'), '.1f')} fps   목표 30",
        f"  판정값         on {result['config']['asd'].get('on_thr')} / off {result['config']['asd'].get('off_thr')} · 출처 {result['config']['asd_source']}",
    ]
    for seat, d in result['detection'].items():
        lines.append(f"  검출 {seat}       박스 없는 프레임 {f(d['miss_rate'], '.1%')}")
    for tag, d in result['tag_on_rates'].items():
        lines.append(f"  태그 {tag:<11} 켜진 프레임 {f(d['on_rate'], '.1%')} ({d['frames']}프레임)")
    tb = result['time_base']
    lines.append(f"  시간축         CSV {'epoch' if tb['csv_is_epoch'] else '미디어'} · t0 {tb['t0']:.3f} · "
                 f"라벨 offset {tb['label_offset']:+.2f}s · 라벨 {tb['label_span'][0]:.1f}~{tb['label_span'][1]:.1f}s · "
                 f"예측 {tb['pred_span'][0]:.1f}~{tb['pred_span'][1]:.1f}s")
    lines.append(f"  결과           {result['out_json']}")
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--pred', required=True, help='예측 CSV (run_pipeline.py / run_asd.py 출력)')
    ap.add_argument('--labels', required=True, help='구간 라벨 CSV(4열) 또는 Audacity 라벨 .txt')
    ap.add_argument('--seats', default='auto', help='좌석 박스 CSV. auto 면 예측 첫 100프레임에서 생성해 라벨 옆에 저장')
    ap.add_argument('--label-offset', type=float, default=0.0, help='라벨 시각 + 이 값 = CSV 세션 시각 (초)')
    ap.add_argument('--t0', type=float, default=None, help='epoch CSV 의 세션 0 초 (기본: 첫 행 timestamp)')
    ap.add_argument('--width', type=int, default=None, help='입력 프레임 폭 px (기본 config live.camera_width)')
    ap.add_argument('--height', type=int, default=None, help='입력 프레임 높이 px (기본 config live.camera_height)')
    ap.add_argument('--out', default=None, help='결과 JSON 경로 (기본 {pred}_eval.json)')
    ap.add_argument('--config', default=str(ROOT / 'config.yaml'))
    a = ap.parse_args(argv)

    config = load_config(a.config)
    width = a.width or int(config['live']['camera_width'])
    height = a.height or int(config['live']['camera_height'])
    result = evaluate(a.pred, a.labels, a.seats, config, width=width, height=height,
                      label_offset=a.label_offset, t0=a.t0, out_json=a.out)
    print(summarize(result))


if __name__ == '__main__':
    main()
