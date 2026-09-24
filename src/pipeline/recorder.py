"""통합 파이프라인의 평가 산출물을 기록한다."""
import csv
import json
import math
from pathlib import Path


HEADER = [
    'timestamp', 'frame_idx', 'track_id', 'bbox_x', 'bbox_y', 'bbox_w', 'bbox_h',
    'is_speaking', 'confidence', 'fps', 'speaking_level', 'yaw', 'pitch', 'roll',
]


class PipelineRecorder:
    """CSV·fps·자막을 스트리밍으로 기록한다. 결과 디렉터리는 호출자가 지정한다."""

    def __init__(self, outdir, tag, write_captions=True):
        outdir = Path(outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        self.csv_file = (outdir / f'{tag}.csv').open('w', newline='', encoding='utf-8')
        self.csv_writer = csv.writer(self.csv_file)
        self.csv_writer.writerow(HEADER)
        self.fps_file = outdir / f'{tag}_fps.txt'
        self.caption_file = None
        if write_captions:
            self.caption_file = (outdir / f'{tag}_captions.jsonl').open('w', encoding='utf-8')
        self._fps = []

    def add_fps(self, value):
        if value > 0 and math.isfinite(value):
            self._fps.append(float(value))

    def write_captions(self, captions):
        if self.caption_file is None:
            return
        for caption in captions:
            self.caption_file.write(json.dumps(caption, ensure_ascii=False, separators=(',', ':')) + '\n')

    def write_frame(self, timestamp, frame_idx, faces, state, scores, fps):
        active = {item['track_id']: item for item in state['active']}
        active_scores = sorted(
            ((track, scores.get(track, float('-inf'))) for track in active),
            key=lambda item: item[1], reverse=True,
        )
        levels = {track: ('primary' if index == 0 else 'secondary')
                  for index, (track, _) in enumerate(active_scores)}
        for face in faces:
            track = int(face['track_id'])
            box = face['bbox']
            pose = face.get('head_pose', (None, None, None))
            self.csv_writer.writerow([
                f'{timestamp:.3f}', frame_idx, track,
                *[int(round(v)) for v in box],
                int(track in active),
                '' if track not in scores else f'{scores[track]:.4f}',
                f'{fps:.1f}', levels.get(track, ''),
                *['' if value is None else f'{value:.1f}' for value in pose],
            ])
        self.add_fps(fps)

    def close(self):
        values = sorted(self._fps)
        if values:
            def percentile(percent):
                index = (len(values) - 1) * percent / 100
                low, high = math.floor(index), math.ceil(index)
                if low == high:
                    return values[low]
                return values[low] + (values[high] - values[low]) * (index - low)
            summary = (f'frames={len(values)} mean={sum(values)/len(values):.1f} '
                       f'min={min(values):.1f} max={max(values):.1f} '
                       f'p50={percentile(50):.1f} p05={percentile(5):.1f}\n')
        else:
            summary = 'frames=0 mean=0.0 min=0.0 max=0.0 p50=0.0 p05=0.0\n'
        self.fps_file.write_text(summary, encoding='utf-8')
        self.csv_file.close()
        if self.caption_file:
            self.caption_file.close()
