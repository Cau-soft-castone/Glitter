#!/usr/bin/env python3
"""
summarize_evals.py — `eval_session.py` 가 낸 `_eval.json` 여러 개를 한 표로 묶는다 (evaluation.md §2 결정 6, 2026-11-06 상민).
  python scripts/eval/summarize_evals.py scripts/results/file_1106_t1_full_eval.json scripts/results/file_1106_t2_eval.json
  python scripts/eval/summarize_evals.py scripts/results/*_eval.json --out docs/eval/results.md

- 표 한 줄 = 영상 하나. NFR 목표를 머리에 두고 미달이면 값 뒤에 ✗ 를 붙인다.
- 라벨 파일 이름에 `pseudo` 가 있으면 "임시" 로 표시한다 (10/28 임시 라벨 결과는 정식 수치가 아니다).
- `--out` 을 주면 파일을 통째로 다시 쓴다. 손으로 고친 내용은 남지 않으니 해설은 experiments.md 에 쓴다.
"""
import argparse
import datetime as dt
import json
from pathlib import Path

NFR = {'ap': 0.90, 'false_alarm': 0.10, 'latency_p90': 0.5, 'fps_p50': 30.0}


def fmt(value, digits=2):
    return '—' if value is None else f'{value:.{digits}f}'


def mark(value, target, lower_is_better):
    """목표 미달이면 ✗."""
    if value is None:
        return '—'
    ok = value <= target if lower_is_better else value >= target
    return f'{value:.2f}' + ('' if ok else ' ✗')


def row_from(path):
    d = json.loads(Path(path).read_text(encoding='utf-8'))
    m = d.get('metrics', {})
    cfg = d.get('config', {})
    asd = cfg.get('asd', {})
    labels = Path(d.get('labels', '')).name
    formal = 'pseudo' not in labels
    n_meas, n_utt, n_miss = m.get('n_measured'), m.get('n_utterances'), m.get('n_missed')
    return {
        'video': d.get('video', Path(path).stem.replace('_eval', '')),
        'n': d.get('n_persons', '—'),
        'labels': labels + ('' if formal else ' (임시)'),
        'commit': d.get('commit', '—'),
        'ap': mark(m.get('ap'), NFR['ap'], lower_is_better=False),
        'fa': mark(m.get('false_alarm'), NFR['false_alarm'], lower_is_better=True)
              + ('' if m.get('false_alarm_excl_tail') is None else f" / {m['false_alarm_excl_tail']:.2f}"),
        'fa_split': ('—' if m.get('false_pairs') is None else
                     f"{m.get('false_tail', 0)} / {m.get('false_other_excl_tail', m.get('false_while_other_speaking'))} / "
                     f"{m.get('false_silence_excl_tail', m.get('false_while_silence'))} (켜진 {m.get('on_pairs')})"),
        'lat': f"{fmt(m.get('latency_p50'))} / {mark(m.get('latency_p90'), NFR['latency_p90'], lower_is_better=True)}"
               + (f" (선점등 포함 p90 {fmt(m.get('latency_incl_lead_p90'))})" if m.get('n_lead') else ''),
        'meas': (f'{n_meas}/{n_utt}' + (f" +{m['n_lead']}선" if m.get('n_lead') else '')) if n_meas is not None else '—',
        'miss': '—' if n_miss is None else str(n_miss),
        'flicker': ('—' if m.get('flicker_segments') is None else
                    f"{m['flicker_segments']} / {m.get('on_segments', '—')}"),
        'fps': mark(m.get('fps_p50'), NFR['fps_p50'], lower_is_better=False) + (' †' if cfg.get('run_mode') and m.get('fps_p50') is not None else ''),
        'thr': f"{asd.get('on_thr', '—')} / {asd.get('off_thr', '—')}" + ('' if str(cfg.get('asd_source', '')).startswith('run snapshot') else ' ?'),
        'formal': formal,
    }


def render(rows, note=None):
    lines = [
        f'# 평가 결과 요약 (생성 {dt.date.today().isoformat()}, `scripts/eval/summarize_evals.py`)',
        '',
        '목표: mAP ≥ 0.90 (NFR-01) · 오경보 ≤ 10% (NFR-02) · 표시 지연 p90 ≤ 0.5s (NFR-03) · fps p50 ≥ 30 (NFR-04). 미달은 ✗.',
        '오경보는 "정의 기준 / 소등 꼬리(config eval.tail_grace_s, 2초) 제외" 병기, ✗ 판정은 정의 기준 (evaluation.md §3 결정 10). 오표시 분해는 꼬리 / 타인 발화 중 / 침묵 쌍 수.',
        '지연은 라벨 시작 → 첫 점등(파이프라인 내부). 두 노트북 중계는 표시 지연 1.0초 + 네트워크(미측정) 각주 (결정 8). '
        '"+N선" 은 라벨 시작 전에 이미 켜져 있던 발화(선점등, 12/3) 수로 p50/p90 에서 빠지며, 괄호의 "선점등 포함 p90" 은 그것을 음수 지연으로 섞은 값.',
        'on/off_thr 는 실행 시점 스냅샷(`{tag}_run.json`, 결정 7) 값. 뒤에 ? 가 붙으면 스냅샷이 없어 평가 시점 config 를 적은 것이라 실행 때 값과 다를 수 있다.',
        'fps p50 의 NFR-04 본 수치는 `run_asd.py` 판정 경로(`{tag}_fps.txt`). † 는 `run_pipeline.py` 프레임 루프 fps(판정은 비동기 스레드라 루프에 안 잡힘)라 보조 수치이고, 웹캠·방 모드는 입력 상한(카메라 30 / 업로드 25)에도 묶인다 (결정 9).',
        '',
        '깜빡임은 0.5초(config eval.flicker_max_s) 미만 점등 구간 수 / 전체 점등 구간 수 (4.4절 보조 지표, 12/1).',
        '',
        '| 영상 | 인원 | 라벨 | commit | mAP | 오경보 (정의 / 꼬리 제외) | 오표시 꼬리 / 타인 / 침묵 | 지연 p50 / p90 (s) | 측정/발화 | 미검출 | 깜빡임 | fps p50 | on/off_thr |',
        '|---|---|---|---|---|---|---|---|---|---|---|---|---|',
    ]
    for r in rows:
        lines.append(f"| {r['video']} | {r['n']} | {r['labels']} | {r['commit']} | {r['ap']} | {r['fa']} | {r['fa_split']} | {r['lat']} | "
                     f"{r['meas']} | {r['miss']} | {r['flicker']} | {r['fps']} | {r['thr']} |")
    if any(not r['formal'] for r in rows):
        lines += ['', '(임시) 는 10/28 임시 라벨 결과. 지연은 STT 경계라 무효, 오경보는 과대. 정식 수치가 아니다.']
    if note:
        lines += ['', note]
    return '\n'.join(lines) + '\n'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('jsons', nargs='+', help='`_eval.json` 파일들')
    ap.add_argument('--out', default=None, help='쓸 markdown 경로 (기본: 표준 출력)')
    ap.add_argument('--note', default=None, help='표 아래 한 줄 메모')
    args = ap.parse_args()
    rows = sorted((row_from(p) for p in args.jsons), key=lambda r: (not r['formal'], r['video']))
    text = render(rows, args.note)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding='utf-8')
        print(f'→ {out} ({len(rows)}행)')
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
