#!/usr/bin/env python3
"""마이크 또는 16 kHz mono PCM WAV로 CLOVA STT 단독 실행."""
import os
# gRPC 기본 DNS 리졸버(c-ares)는 macOS 의 IPv6 전용망 변환(NAT64/CLAT, 아이폰 핫스팟)을 건너뛰어 CLOVA 연결이 UNAVAILABLE 로 실패한다.
# 시스템 리졸버를 쓰게 한다. grpc 를 import 하기 전에 있어야 효과가 있다 (11/6, docs/setup_notes.md).
os.environ.setdefault('GRPC_DNS_RESOLVER', 'native')
import argparse
import json
import math
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from stt import ClovaSTT, STTError


def show(events):
    for event in events:
        print(json.dumps(event, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="mic", help="mic 또는 WAV 파일 경로")
    parser.add_argument("--duration", type=float, default=30, help="마이크 녹음 시간(초)")
    parser.add_argument("--device", type=int, help="마이크 장치 번호")
    args = parser.parse_args()
    if not math.isfinite(args.duration) or args.duration <= 0:
        parser.error("--duration은 양수여야 합니다.")
    client = None
    source = None
    audio = None
    try:
        client = ClovaSTT()
        frames = int(16000 * client.settings["chunk_ms"] / 1000)
        if not 1 <= frames <= 16000:
            raise STTError("chunk_ms는 1~1000 범위로 설정해 주세요.")
        if args.source != "mic":
            source = wave.open(args.source, "rb")
            if (source.getframerate(), source.getnchannels(), source.getsampwidth(), source.getcomptype()) != (16000, 1, 2, "NONE"):
                raise STTError("WAV는 16000 Hz, mono, 16-bit PCM 형식이어야 합니다.")
        else:
            import pyaudio
            audio = pyaudio.PyAudio()
            source = audio.open(format=pyaudio.paInt16, channels=1, rate=16000,
                                input=True, input_device_index=args.device,
                                frames_per_buffer=frames, start=False)
        client.start()
        print("CLOVA 연결 완료. 음성을 전송합니다. 종료: Ctrl+C", flush=True)
        started = time.monotonic()
        if audio:
            source.start_stream()
            while time.monotonic() - started < args.duration:
                client.feed(source.read(frames, exception_on_overflow=True))
                show(client.poll())
            source.stop_stream()
        else:
            samples = 0
            while pcm := source.readframes(frames):
                client.feed(pcm)
                samples += len(pcm) // 2
                show(client.poll())
                time.sleep(max(0, started + samples / 16000 - time.monotonic()))
        show(client.finish())
        print("STT 종료 완료.", flush=True)
        return 0
    except KeyboardInterrupt:
        if client:
            try:
                show(client.finish())
            except STTError as exc:
                print(f"종료 안내: {exc}", file=sys.stderr)
        return 130
    except (STTError, OSError, ValueError, wave.Error) as exc:
        print(f"STT 오류: {exc}", file=sys.stderr)
        return 1
    finally:
        if client:
            client.abort()
        if source:
            source.close()
        if audio:
            audio.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
