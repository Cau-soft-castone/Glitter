#!/usr/bin/env python3
"""카메라 + 공유 마이크 → ASD/CLOVA → 화자 표시 안정화·자막 매칭과 선택적 UI."""
import argparse
import json
import math
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import cv2
import yaml
from asd.pipeline_adapter import ASDAdapter
from pipeline import Pipeline
from pipeline.live import ASDWorker, AudioFanout
from pipeline.recorder import PipelineRecorder
from stt import ClovaSTT


def extract_audio(source):
    """영상에서 ASD/CLOVA 공통 규격인 16kHz mono int16 PCM을 얻는다."""
    proc = subprocess.run(
        ['ffmpeg', '-i', str(source), '-f', 's16le', '-acodec', 'pcm_s16le',
         '-ac', '1', '-ar', '16000', '-'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0 or not proc.stdout:
        detail = proc.stderr.decode(errors='ignore')
        if 'does not contain any stream' in detail or 'Output file is empty' in detail or not proc.stdout:
            raise RuntimeError(f'오디오 트랙이 없는 영상입니다: {source}')
        raise RuntimeError(f'ffmpeg 오디오 추출 실패: {detail[-500:]}')
    return proc.stdout


def run_file(source, args, config):
    """파일 모드: 미디어 시간축과 모든 프레임을 보존해 재현 가능한 결과를 만든다."""
    settings, asd_settings = config['live'], config['asd']
    ui_renderer = None
    show = bool(getattr(args, 'show', False))
    if show:
        import ui
        ui_renderer = ui.initialize(config)
    cap = cv2.VideoCapture(str(source))
    client = recorder = None
    try:
        if not cap.isOpened():
            raise RuntimeError(f'비디오를 열 수 없습니다: {source}')
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration = args.duration
        audio = extract_audio(source)
        # 영상과 음성 모두 같은 구간까지만 전달한다. int16 샘플 경계를 유지한다.
        if duration is not None:
            audio = audio[:int(duration * 16000) * 2]
        adapter = ASDAdapter(asd_settings, 0.0)
        client = None
        recorder = PipelineRecorder(args.outdir, args.tag, write_captions=not args.no_stt)
        pipeline = Pipeline()
        audio_cursor = 0
        frame_idx = 0
        scores = {}
        caption_buffer = []
        show_requested_exit = False
        if not args.no_stt:
            client = ClovaSTT(time_offset=0.0)
            client.start()
        print(f'[파일] {source} / {fps:.3f}fps / {total}프레임 / 모든 프레임 순서 처리', flush=True)
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            media_time = frame_idx / fps
            if duration is not None and media_time >= duration:
                break
            target = int(media_time * 16000) * 2
            pending = []
            while audio_cursor < target and audio_cursor < len(audio):
                end = min(audio_cursor + int(settings['audio_chunk_ms'] * 32), len(audio), target)
                chunk = audio[audio_cursor:end]
                chunk_time = audio_cursor / 32000
                pending.extend(adapter.audio(chunk, chunk_time))
                if client:
                    client.feed(chunk)
                    captions = client.poll()
                    recorder.write_captions(captions)
                    caption_buffer.extend(captions)
                audio_cursor = end
            started = time.perf_counter()
            pending.extend(adapter.video(frame, media_time))
            processing_fps = 1 / max(time.perf_counter() - started, 1e-9)
            for event in pending:
                scores[event['track_id']] = event['score']
            ready = [caption for caption in caption_buffer if caption['t_end'] <= media_time]
            caption_buffer = [caption for caption in caption_buffer if caption['t_end'] > media_time]
            state = pipeline.step(media_time, speakers=pending, captions=ready)
            if ui_renderer is not None:
                faces_snapshot = list(adapter.last_faces)
                ui_renderer.render(frame, state, faces_snapshot)
                cv2.imshow('Glitter · Speaker UI', frame)
                key = cv2.waitKey(1) & 0xFF
                if key in (27, ord('q')):
                    show_requested_exit = True
                    break
            recorder.write_frame(media_time, frame_idx, adapter.last_faces, state, scores, processing_fps)
            if state['active'] or state['captions']:
                print('[매칭]', json.dumps(state, ensure_ascii=False), flush=True)
            frame_idx += 1
        # 남은 오디오를 흘려 마지막 ASD 판정을 만든다.
        while not show_requested_exit and audio_cursor < len(audio):
            end = min(audio_cursor + int(settings['audio_chunk_ms'] * 32), len(audio))
            pending = adapter.audio(audio[audio_cursor:end], audio_cursor / 32000)
            if client:
                client.feed(audio[audio_cursor:end])
                captions = client.poll()
                recorder.write_captions(captions)
                caption_buffer.extend(captions)
            audio_cursor = end
            if pending:
                for event in pending:
                    scores[event['track_id']] = event['score']
                now = audio_cursor / 32000
                ready = [caption for caption in caption_buffer if caption['t_end'] <= now]
                caption_buffer = [caption for caption in caption_buffer if caption['t_end'] > now]
                pipeline.step(now, speakers=pending, captions=ready)
        pending = [] if show_requested_exit else adapter.finish()
        if pending:
            for event in pending:
                scores[event['track_id']] = event['score']
            now = max(frame_idx / fps, audio_cursor / 32000)
            ready = [caption for caption in caption_buffer if caption['t_end'] <= now]
            pipeline.step(now, speakers=pending, captions=ready)
        if client and not show_requested_exit:
            final_captions = client.finish()
            recorder.write_captions(final_captions)
            caption_buffer.extend(final_captions)
        if caption_buffer and not show_requested_exit:
            pipeline.step(max(frame_idx / fps, audio_cursor / 32000), captions=caption_buffer)
        print(f'[완료] {frame_idx}프레임 처리 / 결과: {args.outdir}/{args.tag}.*', flush=True)
        return 0
    finally:
        if client:
            client.abort()
        if recorder:
            recorder.close()
        cap.release()
        if ui_renderer is not None:
            cv2.destroyAllWindows()


def select_microphone(pa, selector):
    """번호·이름 또는 시스템 기본 입력 장치를 선택한다."""
    devices = [pa.get_device_info_by_index(i) for i in range(pa.get_device_count())]
    devices = [d for d in devices if d['maxInputChannels'] > 0]
    if selector is None:
        try:
            return pa.get_default_input_device_info()
        except OSError:
            pass
    else:
        try:
            index = int(selector)
        except ValueError:
            matches = [d for d in devices if selector.casefold() in d['name'].casefold()]
        else:
            matches = [d for d in devices if int(d['index']) == index]
        if matches:
            return matches[0]
    listing = '\n'.join(f"  {int(d['index'])}: {d['name']}" for d in devices)
    raise RuntimeError(f'마이크를 찾을 수 없습니다: {selector!r}\n사용 가능한 입력 장치:\n{listing or "  없음"}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='webcam', help='webcam 또는 영상 파일 경로. 파일은 미디어 시간축으로 처리')
    parser.add_argument('--duration', type=float, help='웹캠은 실행 시간(기본 30초), 파일은 앞 N초만 처리(생략 시 전체)')
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--microphone', help='장치 번호 또는 이름 일부. 생략하면 시스템 기본 입력 장치')
    parser.add_argument('--no-stt', action='store_true', help='CLOVA 호출 없이 ASD 입력만 점검')
    parser.add_argument('--tag', default='session', help='결과 파일 이름 접두어')
    parser.add_argument('--outdir', default=str(ROOT / 'scripts' / 'results'), help='결과 저장 폴더')
    parser.add_argument('--check', action='store_true', help='모델과 설정만 확인. 장치/API 호출 없음')
    parser.add_argument('--show', action='store_true', help='화자 테두리와 자막을 별도 창에 표시')
    args = parser.parse_args()
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error('duration은 양수여야 합니다.')
    with open(ROOT / 'config.yaml', encoding='utf-8') as f:
        config = yaml.safe_load(f)
    settings, asd_settings = config['live'], config['asd']   # 판정값은 asd 절 (2026-09-22 통합)
    for key, value in settings.items():
        if not isinstance(value, (int,float)) or not math.isfinite(value) or value <= 0:
            parser.error(f'config.yaml의 live.{key}는 양수여야 합니다.')
    for key in ('eval_interval', 'eval_window', 'min_window', 'face_max_age', 'min_face_px'):
        value = asd_settings[key]
        if not isinstance(value, (int,float)) or not math.isfinite(value) or value <= 0:
            parser.error(f'config.yaml의 asd.{key}는 양수여야 합니다.')
    if settings['audio_chunk_ms'] > 1000:
        parser.error('audio_chunk_ms는 1000 이하여야 합니다.')
    if asd_settings['eval_window'] < asd_settings['eval_interval']:
        parser.error('asd.eval_window는 asd.eval_interval 이상이어야 합니다.')
    if args.source != 'webcam' and not args.check:
        try:
            return run_file(Path(args.source), args, config)
        except KeyboardInterrupt:
            print('영상 처리를 중단했습니다. 저장된 결과는 유지합니다.', flush=True)
            return 0
        except Exception as exc:
            print(f'파이프라인 오류: {exc}', file=sys.stderr)
            return 1
    if args.duration is None:
        args.duration = 30
    client = cap = mic = pa = worker = reader = recorder = None
    ui_renderer = None
    stop = threading.Event()
    mic_error = []
    exit_code = 0
    try:
        pipeline = Pipeline()
        print('ASD 모델 준비 중…', flush=True)
        adapter = ASDAdapter(asd_settings, time.perf_counter())
        if args.show and not args.check:
            import ui
            ui_renderer = ui.initialize(config)
        if not args.no_stt:
            client = ClovaSTT(time_offset=0.0)
        if args.check:
            print('ASD 모델 / 파이프라인 설정 확인 완료. 장치·API는 사용하지 않았습니다.')
            return 0
        import pyaudio
        cap = cv2.VideoCapture(args.camera)
        if not cap.isOpened():
            raise RuntimeError('카메라를 열 수 없습니다. 실행 앱의 카메라 권한을 확인해 주세요.')
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, settings['camera_width'])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, settings['camera_height'])
        ok, _ = cap.read()
        if not ok:
            raise RuntimeError('카메라 영상을 읽을 수 없습니다.')
        pa = pyaudio.PyAudio()
        device = select_microphone(pa, args.microphone)
        frames = int(16000*settings['audio_chunk_ms']/1000)
        mic = pa.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                      frames_per_buffer=frames, input_device_index=int(device['index']), start=False)
        print(f"[마이크] {int(device['index'])}: {device['name']}", flush=True)
        if client:
            client.start()
        inbox = queue.Queue(maxsize=int(settings['input_queue_size']))
        outbox = queue.Queue(maxsize=int(settings['output_queue_size']))
        fanout = AudioFanout(inbox, client)
        recorder = PipelineRecorder(args.outdir, args.tag, write_captions=not args.no_stt)
        # 장치 기동 지연과 첫 버퍼는 세션 시간에 포함하지 않는다.
        mic.start_stream()
        mic.read(frames, exception_on_overflow=False)
        origin = time.perf_counter()
        epoch_origin = time.time()
        frame_idx = 0
        scores = {}
        adapter.set_origin(origin)
        worker = ASDWorker(adapter, inbox, outbox)
        worker.start()

        def read_audio():
            overflow_reported = False
            try:
                while not stop.is_set():
                    try:
                        # 일시적인 입력 오버플로는 다음 버퍼부터 계속 읽는다.
                        # 손실된 음성을 복구하거나 시계 누적 차이를 보정하지는 않는다.
                        pcm = mic.read(frames, exception_on_overflow=False)
                    except OSError as exc:
                        if 'overflow' not in str(exc).lower():
                            raise
                        if not overflow_reported:
                            print('[마이크 경고] 입력 버퍼가 잠시 넘쳐 해당 오디오 청크를 건너뜁니다.',
                                  file=sys.stderr, flush=True)
                            overflow_reported = True
                        continue
                    fanout.feed(pcm)
            except Exception as exc:
                mic_error.append(str(exc))
                print(f'[마이크 입력 실패] {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
                stop.set()

        reader = threading.Thread(target=read_audio, name='shared-microphone', daemon=True)
        reader.start()
        exit_help = 'Q/Esc 또는 Ctrl+C' if ui_renderer is not None else 'Ctrl+C'
        print(f'통합 입력 시작: {args.duration:g}초. 두 사람이 번갈아 말해 보세요. 종료 {exit_help}', flush=True)
        last_state = None
        last_report = -float('inf')
        dropped_video = 0
        reported_error = False
        seen_tracks = set()
        clock_warning = False
        def collect(final_captions=(), frame=None, frame_started=None):
            nonlocal client, last_state, reported_error
            speakers = []
            captions = list(final_captions)
            while True:
                try:
                    event = outbox.get_nowait()
                    speakers.append(event)
                except queue.Empty:
                    break
            if fanout.stt_error and not reported_error:
                print(f'[STT 중단] {fanout.stt_error} / ASD 입력은 계속됩니다.', flush=True)
                reported_error = True
                if client:
                    client.abort()
                    client = None
            if client:
                try:
                    captions.extend(client.poll())
                except Exception as exc:
                    fanout.disable_stt(exc)
            # 모듈 연결 지점: 외부 응답 대신 공통 이벤트만 파이프라인에 전달한다.
            now = time.perf_counter()-origin
            state = pipeline.step(now, speakers=speakers, captions=captions)
            recorder.write_captions(captions)
            for event in speakers:
                scores[event['track_id']] = event['score']
            faces_snapshot = list(adapter.last_faces) if frame is not None else []
            if ui_renderer is not None and frame is not None:
                ui_renderer.render(frame, state, faces_snapshot)
                cv2.imshow('Glitter · Speaker UI', frame)
                key = cv2.waitKey(1) & 0xFF
                if key in (27, ord('q')):
                    stop.set()
            if frame is not None:
                loop_fps = 1 / max(time.perf_counter() - frame_started, 1e-9)
                recorder.write_frame(epoch_origin + now, frame_idx, faces_snapshot, state, scores, loop_fps)
            for event in state['active']:
                if event['track_id'] not in seen_tracks:
                    seen_tracks.add(event['track_id'])
                    print(f"[화자 감지] track_id={event['track_id']} / color={event['color']}", flush=True)
            for caption in captions:
                print('[자막 수신]', json.dumps(caption, ensure_ascii=False), flush=True)
            if state != last_state:
                print('[매칭]', json.dumps(state, ensure_ascii=False), flush=True)
                last_state = state

        try:
            while not stop.is_set() and time.perf_counter()-origin < args.duration:
                if worker.error:
                    raise RuntimeError(worker.error)
                frame_started = time.perf_counter()
                ok, frame = cap.read()
                timestamp = time.perf_counter()-origin
                if not ok:
                    raise RuntimeError('카메라 입력이 중단됐습니다.')
                # 영상은 최신 프레임 슬롯에 넣고, 오디오 큐를 절대 점유하지 않는다.
                # ASD가 잠시 밀리면 이전 영상 프레임이 최신 프레임으로 대체된다.
                # UI는 프레임을 제자리에서 합성하므로 비동기 ASD 입력은 원본 복사본으로 격리한다.
                asd_frame = frame.copy() if ui_renderer is not None else frame
                if worker.submit_video(timestamp, asd_frame):
                    dropped_video += 1
                collect(frame=frame, frame_started=frame_started)
                frame_idx += 1
                if timestamp-last_report >= settings['report_interval']:
                    elapsed = time.perf_counter()-origin
                    audio_seconds = fanout.samples/16000
                    print(f'[진행] {elapsed:.1f}초 / 처리 영상 {worker.processed["video"]} / 건너뛴 영상 {dropped_video} / 음성 {audio_seconds:.1f}초', flush=True)
                    if abs(elapsed-audio_seconds) > 1.0 and not clock_warning:
                        print('[시계 경고] 경과 시간과 음성 시간이 1초 넘게 벌어졌습니다. 마이크 입력을 확인해 주세요.', flush=True)
                        clock_warning = True
                    last_report = timestamp
        except KeyboardInterrupt:
            print('종료 요청: 남은 결과를 정리합니다.', flush=True)
        finally:
            stop.set()
            reader.join(timeout=settings['shutdown_seconds'])
            if reader.is_alive():
                raise RuntimeError('마이크 작업자가 종료되지 않았습니다.')
            try:
                mic.stop_stream()
            except (OSError, ValueError) as exc:
                # 입력 실패로 이미 닫힌 스트림의 정리 오류가 원인을 덮지 않게 한다.
                print(f'[마이크 종료] {exc}', file=sys.stderr)
                if not mic_error:
                    mic_error.append(f'스트림 종료 실패: {exc}')
            deadline = time.monotonic()+settings['shutdown_seconds']
            # 처리 중 결과 큐를 계속 비워 종료 시 마지막 이벤트를 잃지 않는다.
            while worker.is_alive() and time.monotonic() < deadline:
                worker.request_finish()
                collect()
                worker.join(timeout=0.02)
            if worker.is_alive():
                raise RuntimeError('ASD 종료 시간이 초과됐습니다.')
            if worker.error:
                raise RuntimeError(worker.error)
            collect()
            if client:
                final_captions = client.finish()
                client = None
                collect(final_captions)
            else:
                collect()
        if mic_error:
            raise RuntimeError(f'마이크 입력 실패: {mic_error[0]}')
        print(f'통합 실행 종료. 결과: {args.outdir}/{args.tag}.*', flush=True)
    except Exception as exc:
        if mic_error:
            print(f'파이프라인 오류: 마이크 입력 실패: {mic_error[0]}', file=sys.stderr)
            if str(exc) != f'마이크 입력 실패: {mic_error[0]}':
                print(f'[후속 처리 오류] {exc}', file=sys.stderr)
        else:
            print(f'파이프라인 오류: {exc}', file=sys.stderr)
        exit_code = 1
    finally:
        stop.set()
        if worker:
            worker.stop_requested.set()
            worker.join(timeout=2)
        if client:
            client.abort()
        if mic:
            try:
                mic.close()
            except (OSError, ValueError) as exc:
                print(f'[마이크 정리] {exc}', file=sys.stderr)
                exit_code = 1
        if recorder:
            recorder.close()
        if pa:
            pa.terminate()
        if cap:
            cap.release()
        if ui_renderer is not None:
            cv2.destroyAllWindows()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
