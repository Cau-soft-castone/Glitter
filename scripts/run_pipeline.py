#!/usr/bin/env python3
"""카메라 + 공유 마이크 → ASD/CLOVA → 화자 표시 안정화·자막 매칭과 선택적 UI."""
import os
# gRPC 기본 DNS 리졸버(c-ares)는 macOS 의 IPv6 전용망 변환(NAT64/CLAT, 아이폰 핫스팟)을 건너뛰어 CLOVA 연결이 UNAVAILABLE 로 실패한다.
# 시스템 리졸버를 쓰게 한다. grpc 를 import 하기 전에 있어야 효과가 있다 (11/6, docs/setup_notes.md).
os.environ.setdefault('GRPC_DNS_RESOLVER', 'native')
import argparse
import json
import math
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import cv2
import numpy as np
import yaml
from asd.pipeline_adapter import ASDAdapter
from pipeline import Pipeline
from pipeline.live import ASDWorker, AudioFanout, SttSupervisor
from pipeline.recorder import PipelineRecorder
from pipeline.delay import DisplayDelay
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


def poll_key(frame_idx, every):
    """OpenCV 창의 키 펌프. macOS 에서 waitKey/pollKey 는 호출마다 Cocoa 이벤트 루프를 돌려 약 11ms 를 쓴다
    (docs/experiments.md §7). every 프레임마다 한 번만 돌리면 비용이 1/every 로 주는 대신 창 갱신률도 1/every.
    펌프를 건너뛴 프레임은 '키 없음'(255) 을 돌려준다."""
    if frame_idx % every:
        return 255
    return cv2.waitKey(1) & 0xFF


def key_poll_every(config):
    """config.yaml ui.key_poll_every (기본 1). 양의 정수만 허용."""
    value = (config.get('ui') or {}).get('key_poll_every', 1)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError('config.yaml의 ui.key_poll_every는 양의 정수여야 합니다.')
    return value


def start_relay(args, config):
    """--relay: 중계 서버(src/relay). 합성 프레임을 브라우저로 내보내고 타이핑 문장을 받는다.

    방 모드(11/9): 서버는 바로 뜨지만 파이프라인은 호스트가 방을 만들 때까지 기다린다.
    --pin 을 주면 방을 즉시 만들어 대기 없이 시작한다(측정 스크립트용)."""
    if not getattr(args, 'relay', False):
        return None
    from relay import RelayServer, validate_relay_config
    log_path = Path(args.outdir) / f'{args.tag}_typed.jsonl'
    relay = RelayServer(validate_relay_config(config), log_path)
    relay.start()
    print(f'[중계] 타이핑 기록: {log_path}', flush=True)
    if getattr(args, 'tunnel', False):
        # 다른 인터넷에서도 입장: cloudflared 자식 프로세스가 공개 주소를 받아 온다 (src/relay/tunnel.py). 실패하면 바로 끝낸다.
        from relay.tunnel import Tunnel
        tunnel = Tunnel(relay.settings['port'], relay.settings['https'])
        print('[터널] Cloudflare 공개 주소를 받고 DNS 에 퍼질 때까지 기다리는 중 (인터넷 필요, 보통 20~30초)…', flush=True)
        try:
            relay.public_url = tunnel.start()
        except RuntimeError as exc:
            relay.stop()
            raise SystemExit(f'[터널] 실패: {exc}')
        relay.tunnel = tunnel
        print(f'[터널] 인터넷 어디서나 입장: {relay.public_url}/join', flush=True)
        if not tunnel.dns_ready:
            print('[터널] 주소가 아직 DNS 에 안 퍼졌을 수 있습니다. 안 열리면 30초 뒤 다시 시도 (처음 실패하면 1분간 캐시됨)', flush=True)
    return relay


def wait_for_room(args, relay):
    """호스트가 방을 만들 때까지 기다린다. --pin 이면 즉시 생성. 반환: 계속 진행하면 True, 종료 요청이면 False."""
    if relay is None:
        return True
    port = relay.settings['port']
    if args.pin:
        relay.create_room(args.room, args.pin, args.input)
    else:
        host_url = f'{relay.scheme}://localhost:{port}/host'
        print(f'[방] 호스트 페이지에서 방 이름·PIN 을 정하고 시작하세요: {host_url}', flush=True)
        print('     (브라우저의 인증서 경고는 고급 → 이동 으로 한 번 통과. Ctrl+C 로 취소)', flush=True)
        if not args.no_browser:
            webbrowser.open(host_url)
        while not relay.start_requested.wait(0.2):
            pass
        if relay.end_requested.is_set():
            return False
    status = relay.status(host=True)
    where = '첫 줄은 인터넷 어디서나, 나머지는 같은 네트워크' if status.get('public_url') else '같은 네트워크, https 주의'
    print(f"[방] '{status['name']}' 열림. PIN {status['pin']}. 입장 주소 ({where}):", flush=True)
    for url in status['urls']:
        print(f'        {url}', flush=True)
    if relay.input_mode == 'remote':
        print("[판정 입력] 말하는 쪽 노트북 1대가 올리는 카메라·마이크로 판정합니다 (그 노트북에서 '말로 대화해요' /hearing 로 입장). 이 맥의 카메라·마이크는 쓰지 않습니다.", flush=True)
    else:
        print('[판정 입력] 이 컴퓨터(맥) 카메라·마이크.', flush=True)
    return True


def wait_remote_audio(relay, stop):
    """판정 입력이 참가자 기기일 때 첫 소리 청크를 기다린다. 세션 원점은 그 청크의 시작이다. 종료 요청·Ctrl+C 면 None."""
    last_note = -float('inf')
    try:
        while not stop.is_set() and not relay.end_requested.is_set():
            item = relay.input.next_audio(timeout=0.5)
            if item is not None:
                return item
            if time.perf_counter() - last_note >= 5:
                print("[판정 입력] 말하는 쪽 노트북을 기다리는 중… (그 노트북에서 '말로 대화해요'로 들어와 카메라·마이크 허용. Ctrl+C 로 취소)", flush=True)
                last_note = time.perf_counter()
    except KeyboardInterrupt:
        pass
    return None


def write_run_snapshot(outdir, tag, config, args, mode):
    """실행 시점 설정을 `{tag}_run.json` 으로 남긴다. eval_session.py 가 평가 시점 config 대신 이것을 읽어
    on/off_thr 같은 판정값을 결과에 기록한다 (evaluation.md §3 결정 7, 11/18). 프레임 루프 밖에서 한 번만 쓴다."""
    import datetime as _dt
    import subprocess as _sp
    try:
        commit = _sp.run(['git', 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True, cwd=ROOT).stdout.strip() or None
    except OSError:
        commit = None
    snap = {'tag': tag, 'mode': mode, 'source': str(getattr(args, 'source', None)), 'started': _dt.datetime.now().isoformat(timespec='seconds'),
            'commit': commit, 'argv': sys.argv[1:],
            'config': {'asd': config.get('asd'), 'pipeline': config.get('pipeline'), 'eval': config.get('eval')}}
    path = Path(outdir) / f'{tag}_run.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
    return path


def run_file(source, args, config):
    """파일 모드: 미디어 시간축과 모든 프레임을 보존해 재현 가능한 결과를 만든다."""
    settings, asd_settings = config['live'], config['asd']
    ui_renderer = relay = None
    show = bool(getattr(args, 'show', False))
    poll_every = key_poll_every(config)
    if show or getattr(args, 'relay', False):
        import ui
        ui_renderer = ui.initialize(config)
    relay = start_relay(args, config)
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
        chunk_bytes = int(settings['audio_chunk_ms'] * 32)      # 16kHz int16 mono
        adapter = ASDAdapter(asd_settings, 0.0)
        client = None
        recorder = PipelineRecorder(args.outdir, args.tag, write_captions=not args.no_stt)
        write_run_snapshot(args.outdir, args.tag, config, args, 'file')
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
            # 프레임 시각을 넘지 않는 온전한 청크만 넣는다. 프레임 경계에서 잘라 55샘플 조각이 생기면
            # Silero VAD 상태기가 깨져 발화를 못 잡는다 (11/3, docs/experiments.md §8-3). 나머지는 다음 프레임으로.
            while audio_cursor + chunk_bytes <= target and audio_cursor + chunk_bytes <= len(audio):
                end = audio_cursor + chunk_bytes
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
                if relay is not None:
                    relay.publish(frame)
                if show:
                    cv2.imshow('Glitter · Speaker UI', frame)
                    key = poll_key(frame_idx, poll_every)
                    if key in (27, ord('q')):
                        show_requested_exit = True
                        break
            recorder.write_frame(media_time, frame_idx, adapter.last_faces, state, scores, processing_fps)
            if state['active'] or state['captions']:
                print('[매칭]', json.dumps(state, ensure_ascii=False), flush=True)
            frame_idx += 1
        # 남은 오디오를 흘려 마지막 ASD 판정을 만든다. 마지막 조각만 30ms 미만일 수 있다.
        while not show_requested_exit and audio_cursor < len(audio):
            end = min(audio_cursor + chunk_bytes, len(audio))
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
        if relay is not None:
            relay.stop()
        if show:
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
    parser.add_argument('--relay', action='store_true', help='두 노트북 중계: 합성 영상을 브라우저로 송출하고 타이핑 문장을 받음 (config relay 절)')
    parser.add_argument('--room', default='Glitter', help='--relay 방 이름 (--pin 과 함께 즉시 생성할 때)')
    parser.add_argument('--pin', default=None, help='--relay 방 PIN(숫자 4~8자리)을 미리 정해 호스트 페이지 없이 바로 시작 (측정용)')
    parser.add_argument('--no-browser', action='store_true', help='--relay 시 호스트 페이지를 자동으로 열지 않음')
    parser.add_argument('--tunnel', action='store_true',
                        help='--relay 방에 다른 인터넷(LTE·다른 Wi-Fi)에서도 입장하게 함. Cloudflare Quick Tunnel 로 임시 공개 주소를 받는다 '
                             '(맥에 brew install cloudflared, 참가 기기는 설치 없음). 영상이 Cloudflare 를 거쳐 지연이 늘 수 있음')
    parser.add_argument('--input', choices=['mac', 'remote'], default=None,
                        help="--relay 판정 입력: remote=말하는 쪽 노트북('말로 대화해요' 역할, 1대)이 올리는 카메라·마이크 (기본, config relay.input) / mac=이 컴퓨터 카메라·마이크로 직접 판정 (평가·비상용). 호스트 페이지에서는 고르지 않는다")
    parser.add_argument('--display-delay', type=float, default=None,
                        help='화면을 이만큼(초) 늦게 내보내 테두리·자막을 발화 시점에 맞춤. 생략 시 방 모드(--relay)는 config pipeline.display_delay_s(1.0), 그 외는 0. 파일 모드에는 적용 안 함')
    parser.add_argument('--judge-lookahead', type=float, default=None,
                        help='표시 지연 D 중 이만큼(초)을 화자 판정 앞당김 Δ 로 씀: 화면은 T 프레임, 테두리는 T+Δ 시각의 판정. '
                             '생략 시 config pipeline.judge_lookahead_s(0.25). 0 이면 끔(11/9 동작). 표시 지연이 0 이면 적용 안 함 (12/1, experiments.md §17)')
    args = parser.parse_args()
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error('duration은 양수여야 합니다.')
    if args.pin is not None and not (args.pin.isdigit() and 4 <= len(args.pin) <= 8):
        parser.error('--pin 은 숫자 4~8자리여야 합니다.')
    if args.input is not None and not args.relay:
        parser.error('--input 은 --relay 와 함께 씁니다.')
    if args.tunnel and not args.relay:
        parser.error('--tunnel 은 --relay 와 함께 씁니다.')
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
    if args.display_delay is not None:
        display_delay = args.display_delay
    elif args.relay:
        display_delay = config['pipeline'].get('display_delay_s', 0)   # 방 모드 기본값 (11/10 체감으로 1.0)
    else:
        display_delay = 0      # 한 방에서 노트북 1대로 볼 때는 눈앞 사람과 어긋나므로 끔. 켜려면 --display-delay
    if (isinstance(display_delay, bool) or not isinstance(display_delay, (int, float))
            or not math.isfinite(display_delay) or not 0 <= display_delay <= 10):
        parser.error('표시 지연(--display-delay / pipeline.display_delay_s)은 0 이상 10 이하의 초여야 합니다.')
    if args.judge_lookahead is not None:
        judge_lookahead = args.judge_lookahead
    else:
        judge_lookahead = config['pipeline'].get('judge_lookahead_s', 0) or 0
    if (isinstance(judge_lookahead, bool) or not isinstance(judge_lookahead, (int, float))
            or not math.isfinite(judge_lookahead) or judge_lookahead < 0):
        parser.error('판정 앞당김(--judge-lookahead / pipeline.judge_lookahead_s)은 0 이상의 초여야 합니다.')
    if display_delay > 0 and judge_lookahead > display_delay:
        parser.error(f'판정 앞당김 {judge_lookahead:g}초는 표시 지연 {display_delay:g}초를 넘을 수 없습니다.')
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
        # 방 모드(--relay)는 호스트가 종료할 때까지. 그 외 웹캠은 30초 (11/6 함정: 30초 뒤 조용히 끝남)
        args.duration = float('inf') if args.relay else 30
    client = cap = mic = pa = worker = reader = recorder = None
    ui_renderer = relay = None
    stop = threading.Event()
    mic_error = []
    exit_code = 0
    try:
        pipeline = Pipeline()
        # 표시 지연: 영상을 D초 늦게 그려 그 사이 도착한 판정·자막을 '그 프레임 시각'에 반영한다 (src/pipeline/delay.py).
        delay = DisplayDelay(display_delay, lookahead_s=judge_lookahead) if display_delay > 0 else None
        if delay is not None:
            print(f'[표시 지연] {delay.delay_s:g}초: 테두리·자막을 영상에 맞추기 위해 화면이 실제보다 {delay.delay_s:g}초 늦게 나갑니다.', flush=True)
            if delay.lookahead_s > 0:
                print(f'[판정 앞당김] {delay.lookahead_s:g}초: 테두리는 화면보다 {delay.lookahead_s:g}초 뒤 시각의 판정으로 그립니다 '
                      f'(점등·소등 꼬리 보정, 끄려면 --judge-lookahead 0).', flush=True)
        print('ASD 모델 준비 중…', flush=True)
        adapter = ASDAdapter(asd_settings, time.perf_counter())
        if (args.show or args.relay) and not args.check:
            import ui
            ui_renderer = ui.initialize(config)
        if not args.no_stt:
            client = ClovaSTT(time_offset=0.0)
        if args.check:
            print('ASD 모델 / 파이프라인 설정 확인 완료. 장치·API는 사용하지 않았습니다.')
            return 0
        relay = start_relay(args, config)
        try:
            if not wait_for_room(args, relay):
                print('방이 열리기 전에 종료됐습니다.', flush=True)
                return 0
        except KeyboardInterrupt:
            print('방을 만들기 전에 취소했습니다.', flush=True)
            return 0
        # 판정 입력: 기본은 이 맥의 카메라·마이크. 방 모드에서 호스트가 '참가자 기기' 를 고르면
        # /hearing 브라우저가 올리는 영상·소리를 카메라·마이크 대신 읽는다 (src/relay/remote_input.py).
        remote = relay is not None and relay.input_mode == 'remote'
        frames = int(16000*settings['audio_chunk_ms']/1000)
        feeder = None
        if not remote:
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
            mic = pa.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                          frames_per_buffer=frames, input_device_index=int(device['index']), start=False)
            print(f"[마이크] {int(device['index'])}: {device['name']}", flush=True)
        if client:
            client.start()
        inbox = queue.Queue(maxsize=int(settings['input_queue_size']))
        outbox = queue.Queue(maxsize=int(settings['output_queue_size']))
        fanout = AudioFanout(inbox, client)
        recorder = PipelineRecorder(args.outdir, args.tag, write_captions=not args.no_stt)
        write_run_snapshot(args.outdir, args.tag, config, args, 'relay' if args.relay else 'live')
        if remote:
            # 세션 원점 = 첫 소리 청크의 시작(도착 − 길이). 샘플 시계 0 과 세션 0 이 같아진다.
            first_audio = wait_remote_audio(relay, stop)
            if first_audio is None:
                print('말하는 쪽 노트북이 연결되기 전에 종료됐습니다.', flush=True)
                return 0
            origin = first_audio[2] - len(first_audio[1]) / 32000
            print('[판정 입력] 말하는 쪽 노트북 연결됨. 판정을 시작합니다.', flush=True)
        else:
            # 장치 기동 지연과 첫 버퍼는 세션 시간에 포함하지 않는다.
            mic.start_stream()
            mic.read(frames, exception_on_overflow=False)
            origin = time.perf_counter()
        epoch_origin = time.time() - (time.perf_counter() - origin)
        frame_idx = 0
        video_seq = 0
        scores = {}
        adapter.set_origin(origin)
        worker = ASDWorker(adapter, inbox, outbox)
        worker.start()

        if remote:
            from relay.remote_input import RemoteAudioFeeder
            feeder = RemoteAudioFeeder(fanout, origin, frames, inbox)

            def read_audio():
                item = first_audio
                try:
                    while not stop.is_set():
                        if item is not None:
                            feeder.feed(*item)
                        item = relay.input.next_audio(timeout=0.2)
                except Exception as exc:
                    mic_error.append(str(exc))
                    print(f'[원격 소리 입력 실패] {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
                    stop.set()
        else:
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
        exit_help = 'Q/Esc 또는 Ctrl+C' if args.show else 'Ctrl+C'
        if relay is not None:
            exit_help = '호스트 페이지의 [방 종료] 또는 ' + exit_help
        length = '호스트가 종료할 때까지' if args.duration == float('inf') else f'{args.duration:g}초'
        print(f'통합 입력 시작: {length}. 두 사람이 번갈아 말해 보세요. 종료 {exit_help}', flush=True)
        last_state = None
        last_report = -float('inf')
        frames_at_report = 0          # 카메라 수신 fps 계산용 (어두운 방에서 카메라가 15fps 로 떨어지는지 가른다)
        poll_every = key_poll_every(config)
        dropped_video = 0
        seen_tracks = set()
        clock_warning = False
        shown_idx = 0                 # 기록 CSV 의 frame_idx. 지연 표시에서는 화면에 나간 프레임만 센다
        # STT 가 죽으면(큐 초과·재연결 실패·망 끊김) 몇 초 뒤 새 세션을 만들어 다시 붙인다 (src/pipeline/live.py).
        # 자막 시각은 fanout 이 샘플 시계로 맞춘다. 12/4 데모에서 교체 중 꺼진 STT 가 방이 닫힐 때까지 안 돌아온 문제.
        def new_stt():
            fresh = ClovaSTT(time_offset=0.0)
            fresh.start()
            return fresh
        supervisor = None if client is None else SttSupervisor(
            fanout, new_stt, client,
            delay=config['stt'].get('restart_delay', 3), max_delay=config['stt'].get('restart_max_delay', 30),
            log=lambda message: print(message, flush=True))
        def collect(final_captions=(), frame=None, frame_started=None, timestamp=None):
            nonlocal client, last_state, shown_idx
            speakers = []
            captions = list(final_captions)
            while True:
                try:
                    event = outbox.get_nowait()
                    speakers.append(event)
                except queue.Empty:
                    break
            if supervisor is not None:
                client = supervisor.step()
            if client:
                try:
                    captions.extend(client.poll())
                except Exception as exc:
                    fanout.disable_stt(exc)
            if captions:
                # 자막 도착 시각(세션 시계) — 자막 지연 측정(scripts/eval/caption_latency.py) 전용 필드.
                # 파이프라인·표시 지연은 t_start/t_end/text 만 읽으므로 동작·수치에 영향 없음 (experiments.md §16-3).
                received = round(time.perf_counter() - origin, 3)
                for caption in captions:
                    caption.setdefault('t_received', received)
            # 모듈 연결 지점: 외부 응답 대신 공통 이벤트만 파이프라인에 전달한다.
            recorder.write_captions(captions)          # 자막 기록은 도착 기준 그대로
            now = time.perf_counter()-origin
            faces_snapshot = list(adapter.last_faces) if frame is not None else []
            if delay is None:
                shown_at = now
            else:
                # 지연 표시: 프레임과 이벤트를 버퍼에 넣고, 지연 시계 T = now − D 에 닿은 것만 꺼내 그 시각으로 step 한다.
                if frame is not None:
                    delay.push_frame(timestamp if timestamp is not None else now, frame, faces_snapshot)
                delay.hold(speakers, captions)
                shown_at = delay.clock(now)
                if shown_at < 0:
                    return                             # 아직 버퍼를 채우는 중. 파이프라인 시계는 0 이상이어야 한다
                frame, faces_snapshot, speakers, captions = delay.release(shown_at)
            # 판정 앞당김 Δ: 파이프라인(안정화기)은 T+Δ 시각으로 돌리고 화면은 T 프레임을 그린다. Δ=0 이면 shown_at 그대로.
            judge_at = delay.judge_clock(shown_at) if delay is not None else shown_at
            state = pipeline.step(judge_at, speakers=speakers, captions=captions)
            if delay is not None and delay.lookahead_s > 0 and state['active'] and faces_snapshot:
                # 점등 트랙의 박스는 T+Δ 시각 이벤트의 것이므로 화면 프레임(T)의 얼굴 위치로 바꿔 끼운다.
                # 테두리 본체는 UI 가 프레임 얼굴 마스크로 그리므로 폴백(bbox 실루엣)·기록 CSV 에만 영향.
                frame_boxes = {f['track_id']: f['bbox'] for f in faces_snapshot if 'bbox' in f}
                state = dict(state, active=[dict(a, bbox=frame_boxes.get(a['track_id'], a['bbox'])) for a in state['active']])
            for event in speakers:
                scores[event['track_id']] = event['score']
            if ui_renderer is not None and frame is not None:
                ui_renderer.render(frame, state, faces_snapshot)
                if relay is not None:
                    relay.publish(frame)
                if args.show:
                    cv2.imshow('Glitter · Speaker UI', frame)
                    key = poll_key(shown_idx, poll_every)
                    if key in (27, ord('q')):
                        stop.set()
            if frame is not None:
                loop_fps = 1 / max(time.perf_counter() - frame_started, 1e-9) if frame_started is not None else float('nan')
                recorder.write_frame(epoch_origin + shown_at, shown_idx, faces_snapshot, state, scores, loop_fps)
                shown_idx += 1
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
                if relay is not None and relay.end_requested.is_set():
                    print('호스트가 방을 종료했습니다.', flush=True)
                    break
                if worker.error:
                    raise RuntimeError(worker.error)
                frame_started = time.perf_counter()
                if remote:
                    video_seq, jpeg, arrival = relay.input.next_video(video_seq, timeout=0.2)
                    if jpeg is None:
                        collect()                   # 영상이 안 와도 판정·자막·종료 신호는 흘린다
                        continue
                    frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
                    timestamp = arrival - origin
                    if frame is None or timestamp < 0:
                        continue
                else:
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
                collect(frame=frame, frame_started=frame_started, timestamp=timestamp)
                frame_idx += 1
                if timestamp-last_report >= settings['report_interval']:
                    elapsed = time.perf_counter()-origin
                    audio_seconds = fanout.samples/16000
                    camera_fps = (frame_idx - frames_at_report) / max(timestamp - last_report, 1e-9) if frames_at_report else float('nan')
                    frames_at_report = frame_idx
                    delay_note = '' if delay is None else f' / 지연 버퍼 {delay.buffered_frames}프레임(버림 {delay.dropped_frames})'
                    input_note = '' if feeder is None else (f' / 원격 영상 {relay.input.stats()["video_fps"]}fps'
                                                            f' 무음 채움 {feeder.filled_s:.1f}초 유실 {feeder.gaps} 재시작 {feeder.resets}')
                    stt_note = '' if supervisor is None or not supervisor.restarts else f' / 자막 재연결 {supervisor.restarts}회'
                    print(f'[진행] {elapsed:.1f}초 / 처리 영상 {worker.processed["video"]} / 건너뛴 영상 {dropped_video} / 음성 {audio_seconds:.1f}초 / 카메라 수신 {camera_fps:.1f}fps{delay_note}{input_note}{stt_note}', flush=True)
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
                if mic:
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
            if supervisor is not None:
                supervisor.stop()           # 재연결 중이면 늦게 끝난 연결은 버린다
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
        if relay is not None:
            relay.stop()
        if args.show:
            cv2.destroyAllWindows()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
