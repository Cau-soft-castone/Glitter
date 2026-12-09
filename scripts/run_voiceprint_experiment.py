#!/usr/bin/env python3
"""제품 경로와 분리된 성문 shadow 실험. STT·네트워크·원음 저장은 사용하지 않는다."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from copy import deepcopy
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='webcam', help='webcam 또는 영상 파일')
    parser.add_argument('--duration', type=float, help='웹캠 경과 초 / 파일 미디어 초')
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--microphone', help='입력 장치 번호 또는 이름 일부')
    parser.add_argument('--show', action='store_true')
    parser.add_argument('--voiceprint', choices=('off', 'shadow'), default='off',
                        help='off(기본): 실험 성문 비활성 / shadow: 관측만, ASD 표시는 동일')
    parser.add_argument('--asd-sync', action='store_true', help='웹캠 ASD도 동기 평가. 파일은 항상 동기 평가')
    parser.add_argument('--tag', default='voiceprint', help='결과 이름 접두어')
    parser.add_argument('--outdir', type=Path, default=ROOT / 'scripts/results')
    parser.add_argument('--check', action='store_true', help='장치 없이 설정·로컬 모델 점검')
    args = parser.parse_args(argv)
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error('duration은 유한한 양수여야 합니다.')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', args.tag):
        parser.error('tag는 영숫자로 시작하는 80자 이하의 영숫자·밑줄·점·하이픈이어야 합니다.')
    if args.camera < 0:
        parser.error('camera는 0 이상이어야 합니다.')
    if args.source == 'webcam' and args.duration is None:
        args.duration = 30.0
    return args


def extract_audio(source, duration):
    """루프 전에 로컬 파일의 PCM을 메모리로만 디코딩한다."""
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(source)]
    if duration is not None:
        command += ['-t', str(duration)]
    result = subprocess.run(command + ['-vn', '-f', 's16le', '-acodec', 'pcm_s16le',
                                      '-ac', '1', '-ar', '16000', 'pipe:1'],
                            capture_output=True, check=False)
    if result.returncode or not result.stdout:
        raise RuntimeError('ffmpeg 오디오 추출 실패: ' + result.stderr.decode(errors='replace')[-500:])
    return result.stdout


def file_identity(path):
    path = Path(path).expanduser().resolve()
    with path.open('rb') as handle:
        if handle.read(100).startswith(b'version https://git-lfs.github.com'):
            raise RuntimeError(f'LFS 포인터는 모델로 사용할 수 없습니다: {path}')
        handle.seek(0)
        digest = hashlib.file_digest(handle, 'sha256').hexdigest()
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest}


def effective_asd(args, config):
    settings = dict(config['asd'])
    if args.source != 'webcam' or args.asd_sync:
        settings['async_eval'] = False
    return settings


def preflight(args, config):
    """다운로드·장치 접근 없이 로컬 의존성과 모델을 확인한다."""
    for key in ('audio_chunk_ms', 'input_queue_size', 'output_queue_size', 'shutdown_seconds'):
        value = config['live'][key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'live.{key}는 유한한 양수여야 합니다.')
    if not 1 <= config['live']['audio_chunk_ms'] <= 1000:
        raise ValueError('live.audio_chunk_ms는 1~1000이어야 합니다.')
    models = Path(config['asd']['model_dir']).expanduser()
    identities = {name: file_identity(models / name) for name in (
        'audio_frontend.onnx', 'visual_frontend.onnx', 'av_backend.onnx', 'silero_vad.onnx')}
    # ASDAdapter의 얼굴 검출기는 model_dir을 받지 않으므로 설치 패키지의 실제 탐색 순서를 따른다.
    package = Path(importlib.metadata.distribution('deeptalk-asd').locate_file(''))
    cache = Path(os.environ.get('DEEPTALK_ASD_CACHE_DIR') or
                 str(Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'deeptalk_asd'))
    faces = [Path(os.environ.get('INSPIREFACE_RESOURCE_PATH', '/nonexistent')),
             package / 'weights/Pikachu', cache / 'Pikachu']
    face = next((path for path in faces if path.is_file()), None)
    if face is None:
        raise FileNotFoundError('로컬 Pikachu 모델이 없습니다. 자동 다운로드하지 않습니다.')
    identities['Pikachu'] = file_identity(face)
    # 기존 ASD 생성자의 내장 성문 로드는 실험 flag와 별개다. 모델·worker 추가는 shadow에 한정한다.
    legacy = models / 'wespeaker_zh_cnceleb_resnet34.onnx'
    identities['legacy_asd_voiceprint'] = file_identity(legacy) if legacy.is_file() else None
    if args.show:
        model = Path(config['ui']['model_cache']).expanduser() / 'human_segmentation_pphumanseg_2023mar.onnx'
        identities['ui'] = file_identity(model)
        if identities['ui']['sha256'] != config['ui']['model_sha256']:
            raise RuntimeError('UI 모델 해시가 설정과 다릅니다. 자동 다운로드하지 않습니다.')
    if args.source != 'webcam':
        if shutil.which('ffmpeg') is None:
            raise RuntimeError('ffmpeg가 필요합니다.')
        source = Path(args.source).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError('source는 로컬 영상 파일이어야 합니다.')
        # 로컬 경로만 ffmpeg에 전달하며 네트워크 URL은 받지 않는다.
        args.source = str(source)
    return identities


class Metadata:
    """프레임 루프에서는 상한이 있는 metadata만 메모리에 남긴다."""
    def __init__(self, limit):
        self.rows = deque(maxlen=limit)
        self.counts = Counter()
        self.evicted = 0

    def add(self, result):
        row = result.to_dict()
        # 허용 필드만 기록한다. PCM·벡터가 결과 객체에 추가되어도 저장하지 않는다.
        fields = ('status', 'candidate_id', 'confirmed_id', 'raw_track', 't_start', 't_end',
                  'reason', 'top1', 'margin', 'compute_ms')
        row = {key: row.get(key) for key in fields}
        row['received_monotonic'] = time.monotonic()
        if len(self.rows) == self.rows.maxlen:
            self.evicted += 1
        self.rows.append(row)
        self.counts[str(row['reason'])] += 1


class ShadowSession:
    """실험 코어의 좁은 연결부. 성문 오류만 격리하며 표시 상태는 받지 않는다."""
    def __init__(self, settings, metadata, deterministic=False):
        self.metadata = metadata
        self.lock = threading.RLock()
        self.core = None
        self.worker = None
        self.error = None
        self._saved_summary = None
        self.next_start = 0.0
        self.watermark = 0.0
        self.deterministic = deterministic
        self.timeout = settings['wait_seconds']
        self.scan_step = settings['scan_step_s']
        self.last_now = 0.0
        if not math.isfinite(self.scan_step) or self.scan_step <= 0:
            raise ValueError('voiceprint.scan_step_s는 유한한 양수여야 합니다.')
        try:
            from voiceprint import VoiceprintConfig, VoiceprintCore, SherpaExtractor, ShadowWorker, ExtractionJob
            self.cfg = VoiceprintConfig.from_mapping(settings['core'])
            self.core = VoiceprintCore(self.cfg)
            self.job_type = ExtractionJob
            extractor = SherpaExtractor(str(Path(settings['model_path']).expanduser()),
                                        num_threads=settings['num_threads'])
            if not extractor.available:
                raise RuntimeError('성문 모델을 사용할 수 없습니다.')
            self.worker = ShadowWorker(self.core, extractor, self.cfg)
        except Exception as exc:
            self.error = f'{type(exc).__name__}: {exc}'

    def audio(self, pcm, timestamp):
        if self.error:
            return
        with self.lock:
            try:
                self.core.push_audio(memoryview(pcm).tobytes(), timestamp)
            except Exception as exc:
                self.error = f'{type(exc).__name__}: {exc}'

    def events(self, batches, now):
        self.last_now = now
        if self.error:
            return
        with self.lock:
            try:
                for events in batches:
                    if events:
                        self.core.push_events(events, observed_at=now)
                        self.watermark = max(self.watermark, max(e['t_end'] for e in events))
                # 지연 ASD 결과가 도착한 구간만 처리한다. 현재 얼굴로 과거 PCM을 라벨링하지 않는다.
                while self.next_start + self.cfg.min_segment_s <= min(now, self.watermark) + 1e-8:
                    end = self.next_start + self.cfg.min_segment_s
                    result = self.core.prepare(self.next_start, end, now=now, overlap_free=None)
                    if isinstance(result, self.job_type):
                        self.next_start = end + self.cfg.independent_gap_s
                        self.worker.submit(result)
                        if self.deterministic and not self.worker.wait_idle(self.timeout):
                            raise RuntimeError('성문 파일 처리 대기 시간이 초과됐습니다.')
                    else:
                        self.next_start += self.scan_step
                        self.metadata.add(result)
                    self.poll()
                self.poll()
            except Exception as exc:
                self.error = f'{type(exc).__name__}: {exc}'

    def poll(self):
        if self.worker:
            for result in self.worker.poll():
                self.metadata.add(result)

    def close(self):
        if self._saved_summary is not None:
            return
        if self.worker:
            try:
                if not self.worker.wait_idle(self.timeout):
                    self.error = self.error or '성문 종료 전 대기 시간 초과'
                self.poll()
            except Exception as exc:
                self.error = self.error or f'{type(exc).__name__}: {exc}'
        # close/reset이 PCM·프로필·카운터를 지우기 전에 벡터 없는 요약만 보존한다.
        self._saved_summary = deepcopy(self.summary())
        if self.worker:
            try:
                if not self.worker.close(timeout=self.timeout):
                    self.error = self.error or '성문 worker 종료 시간 초과'
            except Exception as exc:
                self.error = self.error or f'{type(exc).__name__}: {exc}'
        elif self.core:
            self.core.reset()
        self._saved_summary['error'] = self.error

    def summary(self):
        if self._saved_summary is not None:
            return deepcopy(self._saved_summary)
        return {'error': self.error, 'profiles': self.core.profiles if self.core else [],
                'scheduler': {'next_start': self.next_start, 'event_watermark': self.watermark,
                              'observed_until': self.last_now,
                              'unattempted_tail_seconds': max(0.0, self.last_now - self.next_start)},
                'core_counters': dict(self.core.counters) if self.core else {},
                'worker_counters': dict(self.worker.counters) if self.worker else {}}


class AdapterOwner:
    """실행기와 ASD worker가 공유하는 한 번의 finish 경계."""
    def __init__(self, adapter):
        self.adapter = adapter
        self.finished = False
        self.worker_alive = False

    def __getattr__(self, name):
        return getattr(self.adapter, name)

    def finish(self):
        if self.finished:
            return []
        self.finished = True
        return self.adapter.finish()


def select_microphone(pa, selector):
    """제품 helper의 작은 복사본. 번호·고유한 이름 일부·기본 장치를 지원한다."""
    devices = [pa.get_device_info_by_index(i) for i in range(pa.get_device_count())]
    devices = [item for item in devices if item['maxInputChannels'] > 0]
    if selector is None:
        return pa.get_default_input_device_info()
    try:
        index = int(selector)
    except ValueError:
        matches = [item for item in devices if selector.casefold() in item['name'].casefold()]
    else:
        matches = [item for item in devices if int(item['index']) == index]
    if len(matches) != 1:
        raise ValueError(f'마이크를 하나로 선택할 수 없습니다: {selector!r}')
    return matches[0]


def make_worker(adapter, inbox, outbox):
    from pipeline.live import ASDWorker

    class BatchWorker(ASDWorker):
        def emit(self, events):
            # 원본 worker의 per-event 큐 대신 공개 반환 목록 한 개를 원자적으로 전달한다.
            if events:
                self.outbox.put_nowait(deepcopy(events))

    return BatchWorker(adapter, inbox, outbox)


def drain_batches(outbox):
    batches = []
    while True:
        try:
            batches.append(outbox.get_nowait())
        except queue.Empty:
            return batches


def render_frame(renderer, frame, state, faces, cv2):
    if renderer is None:
        return False
    renderer.render(frame, state, faces)
    cv2.imshow('Glitter voiceprint experiment (ASD display)', frame)
    return cv2.waitKey(1) & 0xFF in (27, ord('q'))


def report_progress(config, stats, shadow):
    now = time.monotonic()
    if now - stats.get('last_report_monotonic', now) < config['voiceprint']['progress_seconds']:
        stats.setdefault('last_report_monotonic', now)
        return
    stats['last_report_monotonic'] = now
    summary = shadow.summary() if shadow else {}
    print(f"[진행] {stats['frames']}프레임 / 프로필 {len(summary.get('profiles', []))}개 "
          f"/ 성문 {'중단' if shadow and shadow.error else ('shadow' if shadow else 'off')}", flush=True)


def run_file(args, config, adapter, pipeline, shadow, renderer, stats):
    import cv2
    # 파일은 사전 디코딩하되 아직 도달하지 않은 PCM은 어느 소비자에게도 전달하지 않는다.
    cap = None
    audio = b''
    cursor = 0
    now = 0.0
    chunk_bytes = int(config['live']['audio_chunk_ms'] * 16) * 2

    def consume(events):
        state = pipeline.step(now, speakers=events)
        if shadow:
            shadow.events([events], now)
        return state

    def feed_until(target, final=False):
        nonlocal cursor
        events = []
        target = min(len(audio), int(target * 16000) * 2)
        # 프레임 시각을 넘지 않는 온전한 청크만 넣는다. 프레임 경계에서 자르면 55샘플 조각이 VAD 상태기를
        # 깨뜨려 발화를 못 잡는다 (11/3, docs/experiments.md §8-3). 나머지는 다음 프레임으로, 마지막만 조각 허용.
        while cursor < target and (final or cursor + chunk_bytes <= target):
            end = min(cursor + chunk_bytes, target)
            pcm, timestamp = audio[cursor:end], cursor / 32000
            if shadow:
                shadow.audio(pcm, timestamp)
            events.extend(adapter.audio(pcm, timestamp))
            cursor = end
        return events

    try:
        audio = extract_audio(args.source, args.duration)
        cap = cv2.VideoCapture(args.source)
        if not cap.isOpened():
            raise RuntimeError('영상 파일을 열 수 없습니다.')
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise RuntimeError('영상 FPS가 유효하지 않습니다. 시간축을 추측하지 않습니다.')
        stats['source_fps'] = fps
        while args.duration is None or stats['frames'] / fps < args.duration:
            ok, frame = cap.read()
            if not ok:
                break
            now = stats['frames'] / fps
            events = feed_until(now)
            events.extend(adapter.video(frame, now))
            state = consume(events)
            stats['frames'] += 1
            report_progress(config, stats, shadow)
            if render_frame(renderer, frame, state, list(adapter.last_faces), cv2):
                stats['stop_reason'] = 'q_or_escape'
                break
        else:
            stats['stop_reason'] = 'duration'
        if stats['stop_reason'] not in ('q_or_escape', 'interrupt'):
            now = min(stats['frames'] / fps, args.duration or float('inf'))
            consume(feed_until(now, final=True))
    except KeyboardInterrupt:
        stats['stop_reason'] = 'interrupt'
    finally:
        try:
            consume(adapter.finish())
        finally:
            if cap:
                cap.release()
            stats['audio_samples'] = cursor // 2
            stats['media_seconds'] = now


def run_webcam(args, config, adapter, pipeline, shadow, renderer, stats):
    import cv2
    import pyaudio
    from pipeline.live import AudioFanout

    settings = config['live']
    stop = threading.Event()
    input_lock = threading.RLock()
    errors = []
    cap = pa = mic = worker = reader = None
    inbox = queue.Queue(maxsize=int(settings['input_queue_size']))
    outbox = queue.Queue(maxsize=int(settings['output_queue_size']))
    fanout = AudioFanout(inbox)
    origin = time.perf_counter()

    def collect(frame=None):
        now = time.perf_counter() - origin
        batches = drain_batches(outbox)
        state = pipeline.step(now, speakers=[event for batch in batches for event in batch])
        if shadow:
            with input_lock:
                shadow.events(batches, now)
        if frame is not None and render_frame(renderer, frame, state, list(adapter.last_faces), cv2):
            stats['stop_reason'] = 'q_or_escape'
            stop.set()

    try:
        cap = cv2.VideoCapture(args.camera)
        if not cap.isOpened():
            raise RuntimeError('카메라를 열 수 없습니다.')
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, settings['camera_width'])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, settings['camera_height'])
        pa = pyaudio.PyAudio()
        device = select_microphone(pa, args.microphone)
        stats['microphone'] = {'index': int(device['index']), 'name': device['name']}
        frames = int(16000 * settings['audio_chunk_ms'] / 1000)
        mic = pa.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                      frames_per_buffer=frames, input_device_index=int(device['index']), start=False)
        mic.start_stream()
        # 장치 시작 지연을 제외하고 첫 읽기 완료 뒤 샘플 수 시계의 원점을 맞춘다.
        mic.read(frames, exception_on_overflow=True)
        origin = time.perf_counter()
        adapter.set_origin(origin)
        worker = make_worker(adapter, inbox, outbox)
        worker.start()
        adapter.worker_alive = True

        def read_audio():
            try:
                while not stop.is_set():
                    # 오버플로를 숨기면 샘플 수 시간축이 틀어지므로 입력 오류로 보고한다.
                    pcm = mic.read(frames, exception_on_overflow=True)
                    with input_lock:
                        timestamp = fanout.feed(pcm)
                        if shadow:
                            shadow.audio(pcm, timestamp)
            except Exception as exc:
                if not stop.is_set():
                    errors.append(f'마이크: {exc}')
                stop.set()

        reader = threading.Thread(target=read_audio, name='experiment-microphone', daemon=True)
        reader.start()
        while not stop.is_set() and time.perf_counter() - origin < args.duration:
            if worker.error:
                raise RuntimeError(worker.error)
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError('카메라 입력이 중단됐습니다.')
            if worker.submit_video(time.perf_counter() - origin, frame.copy() if renderer else frame):
                stats['video_replaced'] += 1
            collect(frame)
            stats['frames'] += 1
            report_progress(config, stats, shadow)
    except KeyboardInterrupt:
        stats['stop_reason'] = 'interrupt'
    finally:
        stop.set()
        if reader:
            reader.join(timeout=settings['shutdown_seconds'])
        if mic:
            try:
                mic.stop_stream()
            except (OSError, ValueError) as exc:
                errors.append(f'마이크 종료: {exc}')
            finally:
                try:
                    mic.close()
                except (OSError, ValueError) as exc:
                    errors.append(f'마이크 닫기: {exc}')
        if reader and reader.is_alive():
            reader.join(timeout=1)
            if reader.is_alive():
                errors.append('마이크 작업자 종료 시간 초과')
        try:
            if worker:
                worker.request_finish()
                deadline = time.monotonic() + settings['shutdown_seconds']
                while worker.is_alive() and time.monotonic() < deadline:
                    try:
                        collect()
                    except Exception as exc:
                        errors.append(f'결과 수집: {exc}')
                    worker.join(timeout=0.02)
                if worker.is_alive():
                    worker.stop_requested.set()
                    worker.join(timeout=1)
                    errors.append('ASD 작업자 종료 시간 초과')
                adapter.worker_alive = worker.is_alive()
                collect()
                if worker.error:
                    errors.append(f'ASD: {worker.error}')
                stats['asd_processed'] = dict(worker.processed)
            else:
                adapter.finish()
        finally:
            try:
                if pa:
                    pa.terminate()
            finally:
                if cap:
                    cap.release()
        stats['audio_samples'] = fanout.samples
        if errors:
            raise RuntimeError('; '.join(errors))


def write_results(args, manifest, stats, metadata, shadow):
    summary = {**stats, 'labels_available': False, 'accuracy': None, 'onset_to_outline_p90': None,
               'metadata_counts': dict(metadata.counts), 'metadata_evicted': metadata.evicted,
               'voiceprint': shadow.summary() if shadow else {'status': 'off'},
               'events': list(metadata.rows)}
    args.outdir.mkdir(parents=True, exist_ok=True)
    for suffix, content in (('manifest', manifest), ('summary', summary)):
        # 기존 결과를 덮어쓰지 않는다. 실행 전에 두 파일의 부재를 확인한다.
        with (args.outdir / f'{args.tag}.{suffix}.json').open('x', encoding='utf-8') as handle:
            json.dump(content, handle, ensure_ascii=False, indent=2, allow_nan=False)


def main(argv=None):
    args = parse_args(argv)
    adapter = shadow = renderer = None
    stats = {'frames': 0, 'video_replaced': 0, 'stop_reason': 'eof', 'error': None}
    exit_code = 0
    manifest = None
    try:
        with (ROOT / 'config.yaml').open(encoding='utf-8') as handle:
            config = yaml.safe_load(handle)
        settings = config['voiceprint']
        metadata = Metadata(settings['metadata_limit'])
        for suffix in ('manifest', 'summary'):
            if (args.outdir / f'{args.tag}.{suffix}.json').exists() and not args.check:
                raise FileExistsError(f'결과 tag가 이미 존재합니다: {args.tag}')
        identities = preflight(args, config)
        os.environ['DEEPTALK_ASD_OFFLINE'] = '1'
        if args.voiceprint == 'shadow':
            shadow = ShadowSession(settings, metadata, deterministic=args.source != 'webcam')
        if args.check:
            print(json.dumps({'check': 'ok', 'devices_opened': False, 'models': identities,
                              'effective_asd': effective_asd(args, config),
                              'voiceprint': shadow.summary() if shadow else {'status': 'off'},
                              'legacy_asd_voiceprint': 'ASD 생성자는 기존 내장 모델을 별도로 로드함'},
                             ensure_ascii=False, indent=2))
            return 1 if shadow and shadow.error else 0
        from asd.pipeline_adapter import ASDAdapter
        from pipeline import Pipeline
        pipeline = Pipeline(ROOT / 'config.yaml')
        adapter = AdapterOwner(ASDAdapter(effective_asd(args, config), 0.0))
        if args.show:
            import ui
            renderer = ui.initialize(config)
        revision = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
                                  capture_output=True, text=True, check=False).stdout.strip()
        manifest = {'scope': 'independent_runner_shadow_only', 'revision': revision,
                    'python': platform.python_version(), 'platform': platform.platform(),
                    'source': args.source, 'duration': args.duration, 'show': args.show,
                    'voiceprint_mode': args.voiceprint, 'config': config,
                    'effective_asd': effective_asd(args, config), 'models': identities,
                    'file_forces_sync_asd': args.source != 'webcam', 'stt': False,
                    'time_basis': 'media_sequential_batch' if args.source != 'webcam' else 'live_sample_count',
                    'legacy_asd_voiceprint': 'existing_model_loaded_by_ASDAdapter',
                    'audio_format': 'mono int16 16000Hz',
                    'file_show_is_wallclock_playback': False}
        if args.voiceprint == 'shadow':
            try:
                manifest['models']['experiment_voiceprint'] = file_identity(settings['model_path'])
            except (OSError, RuntimeError) as exc:
                manifest['models']['experiment_voiceprint'] = {'error': str(exc)}
                shadow.error = f'{type(exc).__name__}: {exc}'
        started = time.perf_counter()
        print(f'[시작] {args.voiceprint} / {args.source} / 파일은 미디어 시간순 처리', flush=True)
        try:
            run = run_webcam if args.source == 'webcam' else run_file
            run(args, config, adapter, pipeline, shadow, renderer, stats)
        finally:
            stats['processing_seconds'] = time.perf_counter() - started
            stats['processing_fps'] = stats['frames'] / max(stats['processing_seconds'], 1e-9)
    except KeyboardInterrupt:
        stats['stop_reason'] = 'interrupt'
    except Exception as exc:
        stats['error'] = f'{type(exc).__name__}: {exc}'
        print(stats['error'], file=sys.stderr)
        exit_code = 1
    finally:
        if adapter and not adapter.worker_alive:
            try:
                adapter.finish()
            except Exception as exc:
                stats['cleanup_error'] = f'ASD 종료 실패: {exc}'
                print(stats['cleanup_error'], file=sys.stderr)
                exit_code = 1
        if shadow:
            shadow.close()
        if renderer:
            import cv2
            cv2.destroyAllWindows()
        if manifest is not None:
            try:
                write_results(args, manifest, stats, metadata, shadow)
                profiles = shadow.summary()['profiles'] if shadow else []
                print(f"[종료] {args.voiceprint} / {stats['frames']}프레임 / 프로필 {len(profiles)}개 "
                      f"/ 결과 {args.outdir / args.tag}.{{manifest,summary}}.json")
                if shadow and shadow.error:
                    print(f'[성문 관측 중단] {shadow.error} / ASD 결과는 유지', file=sys.stderr)
            except (OSError, TypeError, ValueError) as exc:
                print(f'결과 저장 실패: {type(exc).__name__}: {exc}', file=sys.stderr)
                exit_code = 1
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
