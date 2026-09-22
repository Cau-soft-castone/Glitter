#!/usr/bin/env python3
"""2단계: 카메라 + 공유 마이크 → ASD/CLOVA → 자막 색 매칭 로그. UI 없음."""
import argparse
import json
import math
import queue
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
from stt import ClovaSTT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=float, default=30)
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--microphone', type=int)
    parser.add_argument('--no-stt', action='store_true', help='CLOVA 호출 없이 ASD 입력만 점검')
    parser.add_argument('--check', action='store_true', help='모델과 설정만 확인. 장치/API 호출 없음')
    args = parser.parse_args()
    if not math.isfinite(args.duration) or args.duration <= 0:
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
    client = cap = mic = pa = worker = reader = None
    stop = threading.Event()
    mic_error = []
    exit_code = 0
    try:
        pipeline = Pipeline()
        print('ASD 모델 준비 중…', flush=True)
        adapter = ASDAdapter(asd_settings, time.perf_counter())
        if not args.no_stt:
            client = ClovaSTT(time_offset=0.0)
        if args.check:
            print('ASD 모델 / 파이프라인 설정 / STT 키 설정 확인 완료. 장치·API는 사용하지 않았습니다.')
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
        frames = int(16000*settings['audio_chunk_ms']/1000)
        mic = pa.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                      frames_per_buffer=frames, input_device_index=args.microphone, start=False)
        if client:
            client.start()
        inbox = queue.Queue(maxsize=int(settings['input_queue_size']))
        outbox = queue.Queue(maxsize=int(settings['output_queue_size']))
        fanout = AudioFanout(inbox, client)
        origin = time.perf_counter()
        adapter.set_origin(origin)
        worker = ASDWorker(adapter, inbox, outbox)
        worker.start()
        mic.start_stream()

        def read_audio():
            try:
                while not stop.is_set():
                    pcm = mic.read(frames, exception_on_overflow=True)
                    fanout.feed(pcm)
            except Exception as exc:
                mic_error.append(str(exc))
                stop.set()

        reader = threading.Thread(target=read_audio, name='shared-microphone', daemon=True)
        reader.start()
        print(f'통합 입력 시작: {args.duration:g}초. 두 사람이 번갈아 말해 보세요. 별도 창 없음 / 종료 Ctrl+C', flush=True)
        last_state = None
        last_report = -float('inf')
        reported_error = False
        seen_tracks = set()
        def collect():
            nonlocal client, last_state, reported_error
            while True:
                try:
                    event = outbox.get_nowait()
                    pipeline.push_speaker(event)
                    if event['track_id'] not in seen_tracks:
                        seen_tracks.add(event['track_id'])
                        print(f"[화자 감지] track_id={event['track_id']} / color={pipeline.color_for(event['track_id'])} / 발화 점수 임계값은 별도 적용", flush=True)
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
                    captions = client.poll()
                except Exception as exc:
                    fanout.disable_stt(exc)
                    captions = []
                for caption in captions:
                    received = time.perf_counter()-origin
                    pipeline.push_caption(caption, received_at=received)
                    print('[자막 수신]', json.dumps(caption, ensure_ascii=False), flush=True)
            state = pipeline.snapshot(time.perf_counter()-origin)
            if state != last_state:
                print('[매칭]', json.dumps(state, ensure_ascii=False), flush=True)
                last_state = state

        try:
            while not stop.is_set() and time.perf_counter()-origin < args.duration:
                if worker.error:
                    raise RuntimeError(worker.error)
                ok, frame = cap.read()
                timestamp = time.perf_counter()-origin
                if not ok:
                    raise RuntimeError('카메라 입력이 중단됐습니다.')
                try:
                    inbox.put_nowait(('video', timestamp, frame))
                except queue.Full as exc:
                    raise RuntimeError('영상/음성 처리 버퍼가 찼습니다. 실행을 중단합니다.') from exc
                collect()
                if timestamp-last_report >= settings['report_interval']:
                    print(f'[진행] {timestamp:.1f}초 / 처리 영상 {worker.processed["video"]} / 음성 {fanout.samples/16000:.1f}초', flush=True)
                    last_report = timestamp
        except KeyboardInterrupt:
            print('종료 요청: 남은 결과를 정리합니다.', flush=True)
        finally:
            stop.set()
            reader.join(timeout=settings['shutdown_seconds'])
            if reader.is_alive():
                raise RuntimeError('마이크 작업자가 종료되지 않았습니다.')
            mic.stop_stream()
            deadline = time.monotonic()+settings['shutdown_seconds']
            # 처리 중 결과 큐를 계속 비워 종료 시 마지막 이벤트를 잃지 않는다.
            sentinel_sent = False
            while worker.is_alive() and time.monotonic() < deadline:
                if not sentinel_sent:
                    try:
                        inbox.put_nowait(None)
                        sentinel_sent = True
                    except queue.Full:
                        pass
                collect()
                worker.join(timeout=0.02)
            if worker.is_alive():
                raise RuntimeError('ASD 종료 시간이 초과됐습니다.')
            if worker.error:
                raise RuntimeError(worker.error)
            collect()
            if client:
                for caption in client.finish():
                    pipeline.push_caption(caption, received_at=time.perf_counter()-origin)
                    print('[마지막 자막]', json.dumps(caption, ensure_ascii=False), flush=True)
                client = None
            collect()
        if mic_error:
            raise RuntimeError(f'마이크 입력 실패: {mic_error[0]}')
        print('통합 실행 종료. 화자 ID/색 유지와 UI는 다음 단계입니다.', flush=True)
    except Exception as exc:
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
            mic.close()
        if pa:
            pa.terminate()
        if cap:
            cap.release()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
