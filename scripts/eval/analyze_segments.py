#!/usr/bin/env python3
"""
analyze_segments.py — 예측 CSV 의 점등 구간을 뜯어본다. 정식 라벨 없이도 돌아간다.

  python scripts/eval/analyze_segments.py --tag demo_video2
  python scripts/eval/analyze_segments.py --tag demo_video2 --labels data/labels/demo_video2.pseudo.csv
  python scripts/eval/analyze_segments.py --tag demo_1027_a            # 라벨·자막 없이 겹침 분포만

무엇을 내는가
  1. 좌석별 점등 구간 수·길이 분포 (히스테리시스 통과 후 is_speaking=1 이 이어진 구간)
  2. 동시 점등 구간 — 둘 이상이 같이 켜진 연속 구간의 길이 분포와 쌍.
     eval.overlap_min_s 후보(0.1/0.2/0.3/0.5초)별로 "동시 발화로 남는" 구간 수를 같이 찍는다 (D5 결정 근거).
  3. --labels 가 있으면 점등 구간을 네 종류로 나눈다 (오경보 원인 분류, 10주차 "오탐 분석").
       정답 일치   같은 좌석 라벨과 겹침
       타인 발화 중 다른 좌석 라벨과만 겹침         → 맞장구·오판정 후보
       무색 자막   로그의 자막은 있지만 색이 없던 구간 → 파이프라인이 판정 유보한 구간
       자막 없음   어떤 자막과도 안 겹침             → 침묵 중 점등 (웃음·끄덕임·STT 누락)
     라벨이 pseudo(자막 색 기반)면 "정답 일치" 는 "파이프라인이 그 색을 붙였다" 는 뜻이지 ASD 가 맞았다는 뜻이 아니다.
  4. 라벨이 없는 5초 이상 공백(대본의 침묵 구간)에서 켜진 시간.

입력은 scripts/results/{tag}.csv (+ {tag}.log 의 [자막 수신] 줄). 좌석은 eval_session 의 자동 생성 규칙.
결과 JSON 은 scripts/results/{tag}_segments.json. 평가 수치(mAP·오경보율)는 eval_session.py 가 맡는다.
"""
import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_session import (ROOT, MISSING_SCORE, assign_seats, auto_seats, dedupe_per_frame,  # noqa: E402
                          load_config, load_labels, load_pred, read_seats, speech_intervals)

OVERLAP_CANDIDATES = (0.1, 0.2, 0.3, 0.5)
DURATION_BINS = ((0.0, 0.3), (0.3, 0.5), (0.5, 1.0), (1.0, 2.0), (2.0, float('inf')))


def read_captions(log_path):
    """로그의 [자막 수신] 줄 → [(t_start, t_end, text)]. 로그가 없으면 빈 목록."""
    caps = []
    if not Path(log_path).exists():
        return caps
    with open(log_path, encoding='utf-8', errors='replace') as f:
        for line in f:
            if line.startswith('[자막 수신] '):
                c = json.loads(line[len('[자막 수신] '):])
                caps.append((float(c['t_start']), float(c['t_end']), c.get('text', '')))
    return caps


def frame_clock(rows):
    """프레임 번호 → 시각. 프레임 간격의 중앙값을 구간 끝에 더해 마지막 프레임 길이를 센다."""
    clock = {}
    for r in rows:
        clock.setdefault(r['frame_idx'], r['t'])
    frames = sorted(clock)
    steps = [clock[b] - clock[a] for a, b in zip(frames, frames[1:]) if clock[b] > clock[a]]
    dt = statistics.median(steps) if steps else 1 / 30
    return frames, clock, dt


def runs(flags, frames, clock, dt):
    """flags[frame] 가 참인 연속 프레임 묶음 → [(t_start, t_end, frame_count)]. 프레임 목록 순서 기준 연속."""
    out, start, count = [], None, 0
    for f in frames:
        if flags.get(f):
            if start is None:
                start = f
            count += 1
            last = f
        elif start is not None:
            out.append((clock[start], clock[last] + dt, count))
            start, count = None, 0
    if start is not None:
        out.append((clock[start], clock[last] + dt, count))
    return out


def overlap_len(a0, a1, intervals):
    return sum(max(0.0, min(a1, e) - max(a0, s)) for s, e in intervals)


def bucket(duration):
    for lo, hi in DURATION_BINS:
        if lo <= duration < hi:
            return f'{lo:.1f}-{hi:.1f}s' if hi != float('inf') else f'{lo:.1f}s+'
    return '?'


def pct(values, p):
    if not values:
        return None
    vs = sorted(values)
    return vs[min(len(vs) - 1, int(round((len(vs) - 1) * p)))]


def analyze(rows, captions, labels, overlap_candidates=OVERLAP_CANDIDATES, silence_gap=5.0):
    frames, clock, dt = frame_clock(rows)
    by_seat = defaultdict(dict)       # seat → frame → row
    for r in rows:
        if r['seat'] is None:
            continue
        by_seat[r['seat']][r['frame_idx']] = r
    seats = sorted(by_seat)

    # 1. 좌석별 점등 구간
    lit = {}
    for seat in seats:
        flags = {f: r['on'] for f, r in by_seat[seat].items()}
        segs = []
        for t0, t1, n in runs(flags, frames, clock, dt):
            scores = [by_seat[seat][f]['score'] for f in frames if t0 <= clock[f] < t1
                      and f in by_seat[seat] and by_seat[seat][f]['score'] is not None]
            segs.append({'seat': seat, 't_start': round(t0, 2), 't_end': round(t1, 2), 'frames': n,
                         'duration': round(t1 - t0, 2),
                         'score_mean': round(statistics.fmean(scores), 2) if scores else None,
                         'score_max': round(max(scores), 2) if scores else None})
        lit[seat] = segs

    # 2. 동시 점등
    lit_count = Counter()
    pair_at = {}
    for seat in seats:
        for f, r in by_seat[seat].items():
            if r['on']:
                lit_count[f] += 1
                pair_at.setdefault(f, []).append(seat)
    multi = runs({f: lit_count[f] >= 2 for f in frames}, frames, clock, dt)
    multi_segs = []
    for t0, t1, n in multi:
        members = Counter()
        for f in frames:
            if t0 <= clock[f] < t1 and lit_count[f] >= 2:
                members['+'.join(sorted(pair_at[f]))] += 1
        multi_segs.append({'t_start': round(t0, 2), 't_end': round(t1, 2), 'frames': n,
                           'duration': round(t1 - t0, 2), 'pair': members.most_common(1)[0][0]})
    total_lit_s = sum(s['duration'] for segs in lit.values() for s in segs)
    overlap = {
        'count': len(multi_segs),
        'total_s': round(sum(s['duration'] for s in multi_segs), 2),
        'duration_p50': pct([s['duration'] for s in multi_segs], 0.5),
        'duration_p90': pct([s['duration'] for s in multi_segs], 0.9),
        'duration_max': max((s['duration'] for s in multi_segs), default=None),
        'by_bucket': dict(Counter(bucket(s['duration']) for s in multi_segs)),
        'by_pair': dict(Counter(s['pair'] for s in multi_segs)),
        'surviving_by_min_s': {str(m): sum(1 for s in multi_segs if s['duration'] >= m) for m in overlap_candidates},
        'share_of_lit_time': round(sum(s['duration'] for s in multi_segs) / total_lit_s, 3) if total_lit_s else None,
        'segments': multi_segs,
    }

    # 3. 라벨·자막 대조
    classified = None
    if labels is not None:
        speech, _ = speech_intervals(labels)
        all_label = [iv for ivs in speech.values() for iv in ivs]
        caption_ivs = [(s, e) for s, e, _ in captions]
        for seat in seats:
            for s in lit[seat]:
                t0, t1 = s['t_start'], s['t_end']
                own = overlap_len(t0, t1, speech.get(seat, []))
                other = overlap_len(t0, t1, [iv for sc, ivs in speech.items() if sc != seat for iv in ivs])
                cap = overlap_len(t0, t1, caption_ivs)
                if own > 0:
                    kind = '정답 일치'
                elif other > 0:
                    kind = '타인 발화 중'
                elif cap > 0:
                    kind = '무색 자막'
                else:
                    kind = '자막 없음'
                s['kind'] = kind
                s['own_s'], s['other_s'] = round(own, 2), round(other, 2)
        classified = {}
        for kind in ('정답 일치', '타인 발화 중', '무색 자막', '자막 없음'):
            segs = [s for seat in seats for s in lit[seat] if s['kind'] == kind]
            scores = [s['score_mean'] for s in segs if s['score_mean'] is not None]
            classified[kind] = {
                'count': len(segs),
                'total_s': round(sum(s['duration'] for s in segs), 2),
                'duration_p50': pct([s['duration'] for s in segs], 0.5),
                'score_mean_p50': pct(scores, 0.5),
                'by_bucket': dict(Counter(bucket(s['duration']) for s in segs)),
                'by_seat': dict(Counter(s['seat'] for s in segs)),
            }
        # 4. 라벨 공백(침묵) 구간
        gaps = []
        bounds = sorted(all_label)
        cursor = clock[frames[0]]
        for s, e in bounds + [(clock[frames[-1]] + dt, clock[frames[-1]] + dt)]:
            if s - cursor >= silence_gap:
                lit_in = sum(overlap_len(cursor, s, [(x['t_start'], x['t_end'])]) for seat in seats for x in lit[seat])
                gaps.append({'t_start': round(cursor, 2), 't_end': round(s, 2), 'length': round(s - cursor, 2),
                             'lit_s': round(lit_in, 2),
                             'captions': [t for a, b, t in captions if a < s and b > cursor]})
            cursor = max(cursor, e)
        classified['silence_gaps'] = gaps

    return {
        'frames': len(frames), 'frame_dt': round(dt, 4), 'seats': seats,
        'lit': {seat: {'count': len(segs), 'total_s': round(sum(s['duration'] for s in segs), 2),
                       'duration_p50': pct([s['duration'] for s in segs], 0.5),
                       'by_bucket': dict(Counter(bucket(s['duration']) for s in segs))}
                for seat, segs in lit.items()},
        'overlap': overlap,
        'classified': classified,
        'segments': [s for seat in seats for s in lit[seat]],
    }


def print_report(tag, result):
    print(f'# {tag}: 프레임 {result["frames"]}, 프레임 간격 {result["frame_dt"]}s, 좌석 {"".join(result["seats"])}')
    print('\n## 좌석별 점등 구간')
    for seat, v in result['lit'].items():
        print(f'  {seat}: {v["count"]}개 / {v["total_s"]}s / 길이 p50 {v["duration_p50"]}s / {v["by_bucket"]}')
    o = result['overlap']
    print(f'\n## 동시 점등: {o["count"]}개 / {o["total_s"]}s (점등 시간의 {o["share_of_lit_time"]})')
    print(f'  길이 p50 {o["duration_p50"]}s / p90 {o["duration_p90"]}s / max {o["duration_max"]}s')
    print(f'  길이 분포 {o["by_bucket"]}')
    print(f'  쌍 {o["by_pair"]}')
    print(f'  overlap_min_s 후보별 남는 구간 수 {o["surviving_by_min_s"]}')
    for s in o['segments']:
        if s['duration'] >= 0.3:
            print(f'    {s["t_start"]:7.2f}-{s["t_end"]:7.2f}  {s["duration"]:.2f}s  {s["pair"]}')
    c = result['classified']
    if c is None:
        print('\n(라벨 없음 — 분류 생략)')
        return
    print('\n## 점등 구간 분류 (라벨·자막 대조)')
    for kind in ('정답 일치', '타인 발화 중', '무색 자막', '자막 없음'):
        v = c[kind]
        print(f'  {kind:7s}: {v["count"]:3d}개 / {v["total_s"]:6.2f}s / 길이 p50 {v["duration_p50"]} / '
              f'점수 p50 {v["score_mean_p50"]} / 좌석 {v["by_seat"]} / 길이 {v["by_bucket"]}')
    print('\n  타인 발화 중·자막 없음 구간 (영상과 대조할 목록):')
    for s in result['segments']:
        if s.get('kind') in ('타인 발화 중', '자막 없음'):
            print(f'    {s["t_start"]:7.2f}-{s["t_end"]:7.2f}  {s["duration"]:.2f}s  {s["seat"]}  '
                  f'점수 {s["score_mean"]}  {s["kind"]}')
    print('\n## 라벨 공백 5초 이상 (대본의 침묵 구간 후보)')
    for g in c['silence_gaps']:
        print(f'  {g["t_start"]:7.2f}-{g["t_end"]:7.2f}  {g["length"]:.1f}s  점등 {g["lit_s"]}s  자막 {g["captions"]}')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tag', required=True, help='scripts/results/{tag}.csv (+ {tag}.log)')
    ap.add_argument('--results', default=str(ROOT / 'scripts' / 'results'))
    ap.add_argument('--labels', default=None, help='라벨 CSV/Audacity txt. 없으면 data/labels/{tag}.pseudo.csv 가 있을 때 그것')
    ap.add_argument('--seats', default=None, help='좌석 CSV. 없으면 자동 생성')
    ap.add_argument('--label-offset', type=float, default=0.0)
    ap.add_argument('--config', default=str(ROOT / 'config.yaml'))
    ap.add_argument('--json', default=None, help='기본 scripts/results/{tag}_segments.json')
    a = ap.parse_args(argv)

    cfg = load_config(a.config)
    width, height = cfg['live']['camera_width'], cfg['live']['camera_height']
    results = Path(a.results)
    rows, _, _ = load_pred(results / f'{a.tag}.csv')
    seats = read_seats(a.seats) if a.seats else auto_seats(rows, width, height)
    rows = dedupe_per_frame(assign_seats(rows, seats, width, height))
    captions = read_captions(results / f'{a.tag}.log')
    labels_path = a.labels or (ROOT / 'data' / 'labels' / f'{a.tag}.pseudo.csv')
    labels = load_labels(labels_path, a.label_offset) if Path(labels_path).exists() else None
    if labels is not None:
        print(f'라벨: {labels_path} ({len(labels)}행){"  ※ pseudo — 정식 수치 아님" if "pseudo" in str(labels_path) else ""}')
    result = analyze(rows, captions, labels)
    result['tag'], result['labels'] = a.tag, str(labels_path) if labels is not None else None
    print_report(a.tag, result)
    out = Path(a.json) if a.json else results / f'{a.tag}_segments.json'
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'\nJSON: {out}')


if __name__ == '__main__':
    main()
