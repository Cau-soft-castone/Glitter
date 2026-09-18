"""16 kHz / mono / signed int16 little-endian PCM → CaptionEvent.

feed()는 네트워크 응답을 기다리지 않는다. poll()은 준비된 자막만 반환한다.
시간은 입력 음성 시작 기준 초이며 time_offset으로 공통 시간축에 맞춘다.
한 인스턴스는 한 스트림에만 사용하고 종료 후에는 새 인스턴스를 만든다.
"""
import json
import math
import os
import queue
import threading
from pathlib import Path
from typing import TypedDict

import grpc
import yaml
from dotenv import load_dotenv

from . import nest_pb2 as pb

ROOT = Path(__file__).resolve().parents[2]
TARGET = "clovaspeech-gw.ncloud.com:50051"


class CaptionEvent(TypedDict):
    t_start: float
    t_end: float
    text: str


class STTError(RuntimeError):
    """인증, 통신, 음성 입력, 응답 오류."""


def parse_caption(payload, offset=0.0):
    """CLOVA 원본 응답을 모듈 안에서만 해석한다."""
    for key in ("config", "recognize", "error"):
        section = payload.get(key)
        if isinstance(section, dict):
            nodes = [section] + [v for v in section.values() if isinstance(v, dict)]
            for node in nodes:
                status = node.get("status")
                if status and status != "Success":
                    raise STTError(f"CLOVA 요청 실패: {status}")
    trans = payload.get("transcription") or payload.get("config") or {}
    text = trans.get("text", "")
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        start = float(trans["startTimestamp"]) / 1000
        end = float(trans["endTimestamp"]) / 1000
    except (KeyError, TypeError, ValueError) as exc:
        raise STTError("CLOVA 자막에 유효한 시간 정보가 없습니다.") from exc
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
        raise STTError("CLOVA 자막 시간 범위가 잘못되었습니다.")
    return CaptionEvent(t_start=offset + start, t_end=offset + end, text=text.strip())


class ClovaSTT:
    def __init__(self, *, time_offset=0.0, config_path=None):
        load_dotenv(ROOT / ".env", override=False)
        self._secret = os.environ.get("CLOVA_STREAM_SECRET_KEY", "").strip()
        if not self._secret:
            raise STTError("프로젝트 .env에 CLOVA_STREAM_SECRET_KEY를 설정해 주세요.")
        target = os.environ.get("CLOVA_GRPC_URL", TARGET).strip()
        # 인증 정보가 임의 호스트로 전달되지 않도록 공식 주소만 사용한다.
        if target != TARGET:
            raise STTError(f"CLOVA_GRPC_URL은 {TARGET}이어야 합니다.")
        with open(config_path or ROOT / "config.yaml", encoding="utf-8") as f:
            self.settings = yaml.safe_load(f)["stt"]
        for key in ("chunk_ms", "queue_chunks", "connect_timeout", "finish_timeout", "gap_ms", "segment_ms"):
            value = self.settings[key]
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise STTError(f"config.yaml의 {key}는 양수여야 합니다.")
        if self.settings["language"] not in ("ko", "en", "ja"):
            raise STTError("지원하지 않는 STT 언어입니다.")
        self.offset = float(time_offset)
        if not math.isfinite(self.offset):
            raise STTError("time_offset은 유한한 초 단위 숫자여야 합니다.")
        self._audio = queue.Queue(maxsize=int(self.settings["queue_chunks"]))
        self._captions = queue.Queue(maxsize=int(self.settings["queue_chunks"]))
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._flushed = threading.Event()
        self._thread = None
        self._channel = None
        self._call = None
        self._error = None
        self._finished = False

    def _check(self):
        if self._error:
            raise STTError(self._error)

    def start(self):
        if self._thread is not None or self._finished:
            raise STTError("이미 사용한 STT 세션입니다. 새 인스턴스를 만들어 주세요.")
        self._thread = threading.Thread(target=self._receive, name="clova-stt", daemon=True)
        self._thread.start()
        if not self._ready.wait(self.settings["connect_timeout"]):
            self.abort()
            raise STTError("CLOVA 연결 시간이 초과됐습니다. 인터넷 연결을 확인해 주세요.")
        self._check()
        return self

    def feed(self, pcm):
        self._check()
        if self._thread is None or not self._ready.is_set() or self._finished or self._stop.is_set():
            raise STTError("STT 세션을 먼저 시작하거나 새 세션을 만들어 주세요.")
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise ValueError("16-bit PCM bytes를 전달해야 합니다.")
        if not pcm:
            return
        if len(pcm) > 32000:
            raise ValueError("한 번에 1초(32000 bytes) 이하의 PCM을 전달해 주세요.")
        try:
            self._audio.put_nowait(pcm)
        except queue.Full as exc:
            self.abort()
            raise STTError("STT 전송이 지연되어 음성 버퍼가 찼습니다. 다시 시작해 주세요.") from exc

    def poll(self):
        self._check()
        result = []
        while True:
            try:
                result.append(self._captions.get_nowait())
            except queue.Empty:
                return result

    def _requests(self):
        config = {
            "transcription": {"language": self.settings["language"]},
            "semanticEpd": {"skipEmptyText": False, "useWordEpd": True,
                            "usePeriodEpd": True, "gapThreshold": int(self.settings["gap_ms"]),
                            "durationThreshold": int(self.settings["segment_ms"])},
        }
        yield pb.NestRequest(type=pb.CONFIG, config=pb.NestConfig(config=json.dumps(config)))
        # 설정 응답을 받은 뒤에 음성 전송을 시작한다.
        while not self._ready.wait(0.1):
            if self._stop.is_set():
                return
        seq = 0
        while not self._stop.is_set():
            try:
                pcm = self._audio.get(timeout=0.1)
            except queue.Empty:
                continue
            seq += 1
            final = pcm is None
            yield pb.NestRequest(type=pb.DATA, data=pb.NestData(
                chunk=b"" if final else pcm,
                extra_contents=json.dumps({"seqId": seq, "epFlag": final})))
            if final:
                # 반이중 종료 전에 마지막 자막과 epFlag 응답을 기다린다.
                while not self._flushed.wait(0.1):
                    if self._stop.is_set():
                        return
                return

    def _receive(self):
        try:
            with grpc.secure_channel(TARGET, grpc.ssl_channel_credentials()) as channel:
                self._channel = channel
                call = channel.stream_stream(
                    "/com.nbp.cdncp.nest.grpc.proto.v1.NestService/recognize",
                    request_serializer=pb.NestRequest.SerializeToString,
                    response_deserializer=pb.NestResponse.FromString)
                self._call = call(self._requests(), metadata=(("authorization", f"Bearer {self._secret}"),))
                for response in self._call:
                    payload = json.loads(response.contents)
                    event = parse_caption(payload, self.offset)
                    if payload.get("config", {}).get("status") == "Success":
                        self._ready.set()
                    if event:
                        self._captions.put_nowait(event)
                    trans = payload.get("transcription") or payload.get("config") or {}
                    if trans.get("epFlag") is True:
                        self._flushed.set()
                        break
                if not self._flushed.is_set() and not self._stop.is_set():
                    raise STTError("CLOVA 연결이 마지막 응답 전에 종료됐습니다.")
        except grpc.RpcError as exc:
            if not self._stop.is_set():
                self._error = f"CLOVA 연결 오류({exc.code().name}). 인증 키와 인터넷 연결을 확인해 주세요."
        except Exception as exc:
            self._error = "자막 소비가 지연되어 버퍼가 찼습니다." if isinstance(exc, queue.Full) else str(exc).replace(self._secret, "[비공개]")
        finally:
            self._stop.set()
            self._ready.set()

    def finish(self):
        if self._finished:
            return self.poll()
        self._finished = True
        if self._thread is None:
            raise STTError("시작하지 않은 STT 세션입니다.")
        self._check()
        try:
            self._audio.put(None, timeout=self.settings["finish_timeout"])
            self._thread.join(self.settings["finish_timeout"])
            self._check()
            if self._thread.is_alive() or not self._flushed.is_set():
                raise STTError("마지막 자막 수신 시간이 초과됐습니다. 일부 자막이 누락될 수 있습니다.")
            return self.poll()
        finally:
            self.abort()

    def abort(self):
        self._stop.set()
        if self._call is not None:
            self._call.cancel()
        if self._channel is not None:
            self._channel.close()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
