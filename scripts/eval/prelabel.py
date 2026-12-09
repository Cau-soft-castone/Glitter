#!/usr/bin/env python3
"""
prelabel.py — Audacity 에서 구간을 "찍는" 대신 "검토" 만 하도록 사전 라벨을 만든다 (2026-11-06, 상민).
  python scripts/eval/prelabel.py --wav data/eval/20261106_3p_t1.wav --pred scripts/results/file_1106_t1_full.csv
  → data/labels/20261106_3p_t1.pre.txt   (Audacity: File → Import → Labels)

원리
  - Silero VAD(ONNX, DeepTalk-ASD 가 쓰는 것과 같은 모델) 로 말소리 구간을 찾는다.
    0.5초 무음이면 구간 분리, 0.3초 미만은 backchannel (evaluation.md §1 결정 1·2 와 같은 값).
  - 예측 CSV 로 좌석을 자동 생성(eval_session.auto_seats)하고, 구간마다 "켜진 프레임이 가장 많은 좌석" 을 화자로 미리 적는다.
  - 둘 이상이 각각 충분히 켜졌으면 두 행으로 적는다 (동시 발화 후보). 사람이 경계를 나눈다.
  - 아무도 안 켜졌으면 `?` 를 적는다. eval_session 은 `?` 를 거부하므로 사람이 반드시 고치게 된다.

이것은 정답 라벨이 아니다
  - 화자 글자는 시스템 예측이다. 그대로 쓰면 시스템으로 시스템을 채점하게 된다. 모든 구간을 듣고 확인한다.
  - 동시 발화는 VAD 가 한 구간으로 합친다. 두 행의 시작·끝을 사람이 따로 잡는다.
  - 웃음·기침은 VAD 가 말소리로 잡을 수 있다. 들으면서 `/laugh`, `B/cough` 처럼 바꾼다.
  - VAD 경계는 사람 귀보다 조금 늦게 켜지고 늦게 꺼지는 경향이 있다. 파형을 보고 0.1초 단위로 다듬는다.

입력 wav 는 라벨링 절차(evaluation.md §1-4)의 `ffmpeg -i x.mp4 -vn -ac 1 -ar 16000 x.wav` 로 만든 16kHz 모노여야 한다.
"""
import argparse
import sys
import wave
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_session import ROOT, assign_seats, auto_seats, load_config, load_pred  # noqa: E402

CHUNK = 512                    # Silero VAD 입력 단위. 16kHz 에서 32ms
CHUNK_S = CHUNK / 16000.0


# ----------------------------------------------------------------------------- 오디오 · VAD
def read_wav_16k(path):
    """16kHz 모노 16bit wav → float32 [-1, 1]. 다른 형식이면 ffmpeg 명령을 안내하고 멈춘다."""
    with wave.open(str(path), 'rb') as w:
        sr, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        if sr != 16000 or ch != 1 or width != 2:
            raise SystemExit(f'{path}: {sr}Hz {ch}ch {width*8}bit — 16kHz 모노 16bit 가 필요하다. '
                             f'ffmpeg -i <mp4> -vn -ac 1 -ar 16000 {path}')
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def vad_probs(audio, model_dir):
    """32ms 단위 말소리 확률. DeepTalk-ASD 에 포함된 Silero ONNX 래퍼를 그대로 쓴다 (수정 없음)."""
    from deeptalk_asd.turn_detector.vad.silero_vad import SileroVAD
    vad = SileroVAD(str(model_dir))
    total = (len(audio) + CHUNK - 1) // CHUNK
    padded = np.zeros(total * CHUNK, dtype=np.float32)
    padded[:len(audio)] = audio
    # prob() 는 벽시계 5초마다 내부 상태를 초기화한다(스트리밍용). 파일 전체를 한 상태로 보려고 청크 함수를 직접 부른다.
    return np.array([vad._prob_chunk(padded[i * CHUNK:(i + 1) * CHUNK]) for i in range(total)], dtype=np.float32)


def segments_from_probs(probs, thr=0.5, min_silence=0.5, min_speech=0.3, chunk_s=CHUNK_S):
    """확률열 → [(start, end, is_short)]. 무음 min_silence 미만은 이어 붙이고, min_speech 미만은 short 로 표시."""
    speech = probs >= thr
    raw = []
    start = None
    for i, s in enumerate(speech):
        if s and start is None:
            start = i
        elif not s and start is not None:
            raw.append((start * chunk_s, i * chunk_s))
            start = None
    if start is not None:
        raw.append((start * chunk_s, len(speech) * chunk_s))
    merged = []
    for s, e in raw:
        if merged and s - merged[-1][1] < min_silence:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(round(s, 2), round(e, 2), (e - s) < min_speech) for s, e in merged]


# ----------------------------------------------------------------------------- 화자 추정
def guess_speakers(segments, pred_rows, overlap_min_s, frame_dt, share_min=0.4):
    """구간마다 켜진 프레임 수가 가장 많은 좌석. 다른 좌석도 share_min 이상·overlap_min_s 이상 켜졌으면 후보로 추가."""
    by_seat = defaultdict(list)
    for r in pred_rows:
        if r.get('seat'):
            by_seat[r['seat']].append((r['t'], r['on']))
    for seat in by_seat:
        by_seat[seat].sort()
    out = []
    for s, e, short in segments:
        on_frames = {}
        for seat, rows in by_seat.items():
            on = sum(1 for t, is_on in rows if s <= t <= e and is_on)
            if on:
                on_frames[seat] = on
        if not on_frames:
            out.append((s, e, short, ['?'], {}))
            continue
        top = max(on_frames, key=on_frames.get)
        speakers = [top]
        n_frames = max(1, int(round((e - s) / frame_dt)))
        for seat, on in sorted(on_frames.items()):
            if seat != top and on / n_frames >= share_min and on * frame_dt >= overlap_min_s:
                speakers.append(seat)
        out.append((s, e, short, speakers, on_frames))
    return out


def frame_interval(pred_rows):
    ts = sorted({r['t'] for r in pred_rows})
    if len(ts) < 2:
        return 1 / 30
    return float(np.median(np.diff(ts)))


def video_size(wav_path):
    """wav 옆의 같은 이름 mp4 에서 프레임 크기를 읽는다. 없으면 None."""
    mp4 = Path(wav_path).with_suffix('.mp4')
    if not mp4.is_file():
        return None
    import cv2
    cap = cv2.VideoCapture(str(mp4))
    try:
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    return (w, h) if w and h else None


# ----------------------------------------------------------------------------- 출력
def write_audacity(rows, path):
    """rows: (start, end, name). Audacity Export Labels 와 같은 `start<TAB>end<TAB>name`."""
    with open(path, 'w', encoding='utf-8') as f:
        for s, e, name in rows:
            f.write(f'{s:.2f}\t{e:.2f}\t{name}\n')


def build_rows(guessed):
    rows = []
    for s, e, short, speakers, _ in guessed:
        for sp in speakers:
            rows.append((s, e, f'{sp}/backchannel' if short else sp))
    rows.sort()
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--wav', required=True, help='16kHz 모노 wav (evaluation.md §1-4 의 ffmpeg 명령으로 추출)')
    ap.add_argument('--pred', required=True, help='같은 영상의 예측 CSV (run_pipeline.py 파일 모드 출력)')
    ap.add_argument('--out', default=None, help='Audacity 라벨 파일 (기본 data/labels/<wav이름>.pre.txt)')
    ap.add_argument('--width', type=int, default=None, help='프레임 폭 px (기본: wav 옆 mp4 에서 읽음, 없으면 config live.camera_width)')
    ap.add_argument('--height', type=int, default=None)
    ap.add_argument('--thr', type=float, default=0.5, help='VAD 말소리 확률 임계')
    ap.add_argument('--min-silence', type=float, default=None, help='구간 분리 무음 (기본 config eval.utterance_gap_s)')
    ap.add_argument('--min-speech', type=float, default=None, help='이보다 짧으면 backchannel (기본 config eval.min_speech_s)')
    ap.add_argument('--overlap-min', type=float, default=None, help='두 번째 화자 후보 최소 점등 시간 (기본 config eval.overlap_min_s)')
    ap.add_argument('--config', default=str(ROOT / 'config.yaml'))
    args = ap.parse_args()

    cfg = load_config(args.config)
    ev = cfg.get('eval', {})
    min_silence = args.min_silence if args.min_silence is not None else float(ev.get('utterance_gap_s', 0.5))
    min_speech = args.min_speech if args.min_speech is not None else float(ev.get('min_speech_s', 0.3))
    overlap_min = args.overlap_min if args.overlap_min is not None else float(ev.get('overlap_min_s', 0.5))
    model_dir = Path(cfg.get('asd', {}).get('model_dir', '~/.cache/deeptalk_asd')).expanduser()

    size = (args.width, args.height) if args.width and args.height else video_size(args.wav)
    if size is None:
        live = cfg.get('live', {})
        size = (int(live.get('camera_width', 1280)), int(live.get('camera_height', 720)))
    width, height = size

    audio = read_wav_16k(args.wav)
    audio_s = len(audio) / 16000.0
    probs = vad_probs(audio, model_dir)
    segments = segments_from_probs(probs, args.thr, min_silence, min_speech)

    pred_rows, _, is_epoch = load_pred(args.pred)
    if is_epoch:
        print('[경고] 예측 CSV 가 epoch 시각(웹캠 모드)이다. wav 와 시작이 다르면 화자 추정이 어긋난다.', file=sys.stderr)
    pred_s = max(r['t'] for r in pred_rows)
    if abs(pred_s - audio_s) > 2.0:
        print(f'[경고] wav {audio_s:.1f}s 와 예측 CSV {pred_s:.1f}s 길이가 다르다. 같은 영상이 맞는지 확인.', file=sys.stderr)
    seats = auto_seats(pred_rows, width, height)
    assign_seats(pred_rows, seats, width, height)
    guessed = guess_speakers(segments, pred_rows, overlap_min, frame_interval(pred_rows))

    out = Path(args.out) if args.out else ROOT / 'data' / 'labels' / (Path(args.wav).stem + '.pre.txt')
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = build_rows(guessed)
    write_audacity(rows, out)

    speech_total = sum(e - s for s, e, short, *_ in guessed if not short)
    counts = defaultdict(int)
    for _, _, name in rows:
        counts[name.split('/')[0] or '/'] += 1
    unknown = [(s, e) for s, e, short, sp, _ in guessed if sp == ['?']]
    overlaps = [(s, e, sp) for s, e, short, sp, _ in guessed if len(sp) > 1]
    print(f'오디오 {audio_s:.1f}s, 프레임 {width}x{height}, 좌석 {"".join(seats)}')
    print(f'구간 {len(guessed)}개 (발화 {sum(1 for g in guessed if not g[2])}, backchannel 후보 {sum(1 for g in guessed if g[2])}), '
          f'발화 합계 {speech_total:.1f}s')
    print('화자별 행 수: ' + ', '.join(f'{k} {v}' for k, v in sorted(counts.items())))
    if unknown:
        print(f'아무도 안 켜진 구간 {len(unknown)}개 → `?` 로 적음. 반드시 고칠 것: '
              + ', '.join(f'{s:.1f}~{e:.1f}' for s, e in unknown[:12]) + (' …' if len(unknown) > 12 else ''))
    if overlaps:
        print(f'동시 발화 후보 {len(overlaps)}개 (두 행으로 적음, 경계는 사람이 나눌 것): '
              + ', '.join(f'{s:.1f}~{e:.1f} {"+".join(sp)}' for s, e, sp in overlaps))
    print(f'→ {out}  (Audacity: File → Import → Labels. 검토 후 Export Labels 로 .pre 없는 이름으로 저장)')


if __name__ == '__main__':
    main()
