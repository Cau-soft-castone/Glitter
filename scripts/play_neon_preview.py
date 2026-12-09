#!/usr/bin/env python3
"""PipelineRecorder CSV를 읽어 원본 영상을 공통 UI 렌더러로 재생한다."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import time
from pathlib import Path
import sys

import cv2
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from ui import initialize
from ui.preview import (
    SpeakerTimeline,
    assign_caption_colors,
    load_caption_events,
    load_faces_by_frame,
    state_at,
)


WINDOW_TITLE = 'Glitter · Speaker Outline Preview'
SEEK_SECONDS = 5
# ffplay 프로세스가 오디오 장치를 여는 동안 영상이 먼저 나가지 않도록 한다.
# 장치별 차이가 있으면 환경 변수 GLITTER_AUDIO_STARTUP_DELAY로 조정할 수 있다.
AUDIO_STARTUP_DELAY = 0.20


class AudioPlayer:
    """미리보기 영상의 오디오를 ffplay로 재생한다.

    OpenCV는 프레임 표시만 담당하므로 오디오를 별도 프로세스로 재생한다.
    ffplay가 없는 환경에서도 영상 미리보기 자체는 계속 실행되도록 한다.
    """

    def __init__(self, source: Path) -> None:
        self.source = source
        self.command = shutil.which('ffplay')
        self.process: subprocess.Popen[bytes] | None = None
        self.warned = False
        try:
            self.startup_delay = max(
                0.0, float(os.environ.get(
                    'GLITTER_AUDIO_STARTUP_DELAY', AUDIO_STARTUP_DELAY
                ))
            )
        except ValueError:
            self.startup_delay = AUDIO_STARTUP_DELAY

    @property
    def available(self) -> bool:
        return self.command is not None

    def stop(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None

    def play(self, offset_seconds: float) -> None:
        if not self.available:
            if not self.warned:
                print('ffplay를 찾을 수 없어 오디오 없이 영상을 재생합니다.', file=sys.stderr)
                self.warned = True
            return
        self.stop()
        self.process = subprocess.Popen(
            [
                self.command,
                '-hide_banner',
                '-loglevel', 'quiet',
                '-nodisp',
                '-vn',
                '-autoexit',
                '-ss', f'{max(0.0, offset_seconds):.3f}',
                str(self.source),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def clamp_frame(frame_index: int, total_frames: int) -> int:
    return max(0, min(max(0, total_frames - 1), frame_index))


def playback_frame(anchor_frame: int, elapsed: float, fps: float, total_frames: int) -> int:
    """벽시계 기준 재생 위치를 계산해 처리 지연이 누적되지 않게 한다."""
    return clamp_frame(anchor_frame + int(max(0.0, elapsed) * fps), total_frames)


def timestamp_text(frame_index: int, fps: float, total_frames: int) -> str:
    def format_seconds(value: float) -> str:
        minutes, seconds = divmod(int(max(0, value)), 60)
        return f'{minutes:02d}:{seconds:02d}'

    return f'{format_seconds(frame_index / fps)} / {format_seconds(total_frames / fps)}'


def draw_hud(frame, frame_index: int, fps: float, total_frames: int, playing: bool) -> None:
    status = 'PLAYING' if playing else 'PAUSED'
    text = f'{status}  {timestamp_text(frame_index, fps, total_frames)}'
    help_text = 'Space Play/Pause   A/D Seek 5s   R Restart   Esc Quit'
    panel = frame.copy()
    cv2.rectangle(panel, (14, 14), (760, 70), (14, 18, 29), -1)
    cv2.addWeighted(panel, 0.72, frame, 0.28, 0, frame)
    cv2.putText(frame, text, (28, 39), cv2.FONT_HERSHEY_SIMPLEX, 0.60, (230, 242, 255), 1, cv2.LINE_AA)
    cv2.putText(frame, help_text, (28, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 205, 226), 1, cv2.LINE_AA)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='원본 영상 경로')
    parser.add_argument('--csv', required=True, type=Path, help='PipelineRecorder 14열 CSV')
    parser.add_argument('--captions', type=Path, help='CaptionEvent JSONL 파일')
    parser.add_argument('--paused', action='store_true', help='일시정지 상태로 시작')
    args = parser.parse_args()

    capture = cv2.VideoCapture(str(args.source))
    if not capture.isOpened():
        raise RuntimeError(f'영상을 열 수 없습니다: {args.source}')
    frame_width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = capture.get(cv2.CAP_PROP_FPS) or 24.0
    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames < 1:
        raise RuntimeError('영상 프레임 수를 읽을 수 없습니다.')

    with (ROOT / 'config.yaml').open(encoding='utf-8') as stream:
        config = yaml.safe_load(stream)
    pipeline_settings = config['pipeline']
    colors = pipeline_settings['colors']
    caption_seconds = pipeline_settings['caption_seconds']
    max_captions = pipeline_settings['max_captions']
    min_coverage = pipeline_settings['min_coverage']
    faces_by_frame = load_faces_by_frame(args.csv, frame_width, colors)
    caption_events = []
    if args.captions:
        caption_events = assign_caption_colors(
            load_caption_events(args.captions),
            SpeakerTimeline.from_csv(args.csv, frame_width, colors),
            min_coverage=min_coverage,
        )
    # 모델 다운로드·로드는 재생 루프 전에 한 번만 수행한다.
    renderer = initialize(config)
    audio = AudioPlayer(args.source)

    cv2.namedWindow(WINDOW_TITLE, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW_TITLE, frame_width, frame_height)
    playing = not args.paused
    frame_index = 0
    shown_index = -1
    play_anchor_time = time.perf_counter()
    play_anchor_frame = frame_index
    if playing:
        audio.play(frame_index / fps)
        play_anchor_time += audio.startup_delay
    try:
        while True:
            now = time.perf_counter()
            if playing:
                elapsed = now - play_anchor_time
                frame_index = playback_frame(play_anchor_frame, elapsed, fps, total_frames)
                if play_anchor_frame + int(max(0.0, elapsed) * fps) >= total_frames:
                    playing = False
                    audio.stop()
            if shown_index != frame_index:
                capture_position = int(round(capture.get(cv2.CAP_PROP_POS_FRAMES)))
                if capture_position != frame_index:
                    capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
                ok, frame = capture.read()
                if not ok:
                    playing = False
                    audio.stop()
                    continue
                faces = faces_by_frame.get(frame_index, [])
                state = state_at(
                    faces, frame_index / fps, caption_events,
                    caption_seconds=caption_seconds, max_captions=max_captions,
                )
                renderer.render(frame, state, faces)
                draw_hud(frame, frame_index, fps, total_frames, playing)
                cv2.imshow(WINDOW_TITLE, frame)
                shown_index = frame_index

            delay = 20
            if playing:
                next_frame_at = play_anchor_time + (frame_index - play_anchor_frame + 1) / fps
                delay = max(1, min(20, int(max(0.0, next_frame_at - time.perf_counter()) * 1000)))
            key = cv2.waitKey(delay) & 0xFF
            if key in (27, ord('q')):
                break
            if key == ord(' '):
                playing = not playing
                if playing:
                    play_anchor_time = time.perf_counter() + audio.startup_delay
                    play_anchor_frame = frame_index
                    audio.play(frame_index / fps)
                else:
                    audio.stop()
                continue
            if key in (81, ord('a')):
                frame_index = clamp_frame(frame_index - int(fps * SEEK_SECONDS), total_frames)
                playing = False
                audio.stop()
                continue
            if key in (83, ord('d')):
                frame_index = clamp_frame(frame_index + int(fps * SEEK_SECONDS), total_frames)
                playing = False
                audio.stop()
                continue
            if key == ord('r'):
                frame_index = 0
                playing = False
                audio.stop()
                continue
    finally:
        audio.stop()
        capture.release()
        cv2.destroyAllWindows()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
