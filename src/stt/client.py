"""16 kHz / mono / signed int16 little-endian PCM → CaptionEvent.

feed()는 네트워크 응답을 기다리지 않는다. poll()은 준비된 자막만 반환한다.
시간은 입력 음성 시작 기준 초이며 time_offset으로 공통 시간축에 맞춘다.
한 인스턴스 안에서 CLOVA의 5분 연결 제한 전에 스트림을 자동 교체한다.
교체 때 마지막 응답을 finish_timeout 안에 못 받으면 그 연결을 끊고 새로 잇는다(12/9. 12/4 데모에서
응답을 기다리는 동안 음성 큐가 차 STT 가 통째로 꺼진 문제). 세션 도중 죽어 새 인스턴스로 이어 붙일 때는
rebase(세션 시계 초)로 자막 시각을 맞춘다.
"""
import json
import math
import os
import queue
import threading
import time
from pathlib import Path
from typing import TypedDict

import grpc
import yaml
from dotenv import load_dotenv

from . import nest_pb2 as pb

ROOT = Path(__file__).resolve().parents[2]
TARGET = "clovaspeech-gw.ncloud.com:50051"


class _StreamEnded(RuntimeError):
    """마지막 응답 없이 스트림이 닫혀 재연결이 필요한 상태."""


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
        for key in ("chunk_ms", "queue_chunks", "connect_timeout", "finish_timeout",
                    "reconnect_seconds", "reconnect_attempts", "reconnect_delay",
                    "gap_ms", "segment_ms"):
            value = self.settings[key]
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise STTError(f"config.yaml의 {key}는 양수여야 합니다.")
        if self.settings["language"] not in ("ko", "en", "ja"):
            raise STTError("지원하지 않는 STT 언어입니다.")
        if self.settings["reconnect_seconds"] >= 300:
            raise STTError("reconnect_seconds는 CLOVA 연결 제한보다 짧은 300 미만이어야 합니다.")
        if int(self.settings["reconnect_attempts"]) != self.settings["reconnect_attempts"]:
            raise STTError("reconnect_attempts는 양의 정수여야 합니다.")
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
        self._queued_session_samples = 0
        self._feed_lock = threading.Lock()
        self.rotate_timeouts = 0    # 교체 응답 대기 시한 초과로 끊고 새로 이은 횟수(진단용)

    def _check(self):
        if self._error:
            raise STTError(self._error)

    def rebase(self, time_offset):
        """자막 시각의 기준점을 바꾼다. 응답을 해석할 때마다 읽으므로 start() 뒤, 첫 feed() 전에 불러도 된다."""
        time_offset = float(time_offset)
        if not math.isfinite(time_offset):
            raise STTError("time_offset은 유한한 초 단위 숫자여야 합니다.")
        self.offset = time_offset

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
        with self._feed_lock:
            self._queued_session_samples += len(pcm) // 2
            rotate_after = self._queued_session_samples >= int(
                16000 * self.settings["reconnect_seconds"])
            if rotate_after:
                self._queued_session_samples = 0
            try:
                # PCM과 교체 표식을 한 큐 항목으로 넣어 둘 중 하나만 들어가는 일을 막는다.
                self._audio.put_nowait((pcm, rotate_after))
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

    def _requests(self, session_ready, state):
        config = {
            "transcription": {"language": self.settings["language"]},
            "semanticEpd": {"skipEmptyText": False, "useWordEpd": True,
                            "usePeriodEpd": True, "gapThreshold": int(self.settings["gap_ms"]),
                            "durationThreshold": int(self.settings["segment_ms"])},
        }
        yield pb.NestRequest(type=pb.CONFIG, config=pb.NestConfig(config=json.dumps(config)))
        # 설정 응답을 받은 뒤에 음성 전송을 시작한다.
        while not session_ready.wait(0.1):
            if self._stop.is_set() or state["closed"].is_set():
                return
        seq = 0
        while not self._stop.is_set() and not state["closed"].is_set():
            try:
                item = self._audio.get(timeout=0.1)
            except queue.Empty:
                continue
            final = item is None
            pcm, rotate_after = (b"", False) if final else item
            state["samples"] += len(pcm) // 2
            state["finished"] = final
            seq += 1
            yield pb.NestRequest(type=pb.DATA, data=pb.NestData(
                chunk=b"" if final else pcm,
                extra_contents=json.dumps({"seqId": seq, "epFlag": final})))
            if final or rotate_after:
                if rotate_after:
                    seq += 1
                    yield pb.NestRequest(type=pb.DATA, data=pb.NestData(
                        chunk=b"", extra_contents=json.dumps({"seqId": seq, "epFlag": True})))
                # 반이중 종료 전에 마지막 자막과 epFlag 응답을 기다린다. 교체(rotate)라면 finish_timeout 까지만:
                # 느린 망에서 응답이 안 오면 그 연결을 끊고 새로 잇는다(그동안 큐에 쌓인 음성은 다음 연결로 간다).
                deadline = None if final else time.monotonic() + float(self.settings["finish_timeout"])
                while not state["flushed"].wait(0.1):
                    if self._stop.is_set() or state["closed"].is_set():
                        return
                    if deadline is not None and time.monotonic() >= deadline:
                        state["rotate_timeout"] = True
                        call = self._call
                        if call is not None:
                            call.cancel()
                        return
                return

    def _receive_session(self, session_base, state):
        session_ready = threading.Event()
        try:
            self._run_session(session_ready, session_base, state)
        finally:
            # 세션이 어떻게 끝났든 요청 생성기(gRPC 전송 스레드)가 대기 루프에서 빠져나오게 한다.
            state["closed"].set()

    @staticmethod
    def _new_state():
        return {"samples": 0, "finished": False, "flushed": threading.Event(),
                "closed": threading.Event(), "rotate_timeout": False}

    def _run_session(self, session_ready, session_base, state):
        with grpc.secure_channel(TARGET, grpc.ssl_channel_credentials()) as channel:
            self._channel = channel
            call = channel.stream_stream(
                "/com.nbp.cdncp.nest.grpc.proto.v1.NestService/recognize",
                request_serializer=pb.NestRequest.SerializeToString,
                response_deserializer=pb.NestResponse.FromString)
            self._call = call(self._requests(session_ready, state),
                              metadata=(("authorization", f"Bearer {self._secret}"),))
            for response in self._call:
                payload = json.loads(response.contents)
                # offset 은 rebase() 로 바뀔 수 있어 응답마다 읽는다.
                event = parse_caption(payload, self.offset + session_base)
                if payload.get("config", {}).get("status") == "Success":
                    session_ready.set()
                    self._ready.set()
                if event:
                    self._captions.put_nowait(event)
                trans = payload.get("transcription") or payload.get("config") or {}
                if trans.get("epFlag") is True:
                    state["flushed"].set()
                    break
            if not state["flushed"].is_set() and not self._stop.is_set():
                raise _StreamEnded("CLOVA 연결이 마지막 응답 전에 종료됐습니다.")
        return state

    def _receive(self):
        session_base = 0.0          # 이전 세션들이 보낸 음성 길이(초). 자막 시각 = offset + base + 세션 안 시각
        retries = 0
        try:
            while not self._stop.is_set():
                state = self._new_state()
                try:
                    self._receive_session(session_base, state)
                    session_base += state["samples"] / 16000
                    retries = 0
                    if state["finished"]:
                        self._flushed.set()
                        return
                except (grpc.RpcError, _StreamEnded) as exc:
                    session_base += state["samples"] / 16000
                    if state["rotate_timeout"]:
                        # 교체 응답을 finish_timeout 안에 못 받아 우리가 끊은 것. 장애가 아니라 바로 다음 연결로.
                        self.rotate_timeouts += 1
                        continue
                    retries += 1
                    if retries > int(self.settings["reconnect_attempts"]):
                        if isinstance(exc, grpc.RpcError):
                            detail = f"{exc.code().name}"
                        else:
                            detail = str(exc)
                        raise STTError(f"CLOVA 자동 재연결에 실패했습니다({detail}).") from exc
                    if self._stop.wait(self.settings["reconnect_delay"]):
                        return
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
