"""두 노트북 중계 서버 (표준 라이브러리만 사용).

비장애인 노트북(파이프라인 실행)이 이 서버를 띄우고, 장애인 노트북은 브라우저로 접속한다. 줌 1:1 통화처럼
각자 "상대 카메라 크게, 내 모습 작게".
  GET  /              장애인용: Glitter 합성 영상(크게) + 내 카메라(작게) + 입력창 + 보낸 문장
  GET  /hearing       비장애인용: 장애인 카메라(크게) + Glitter 합성 영상(작게) + 타이핑 문장·입력 중 표시
  GET  /stream        Glitter 합성 영상 MJPEG
  GET  /camera-stream 장애인 노트북 카메라 MJPEG (브라우저가 /camera 로 올린 것)
  POST /camera        image/jpeg 본문 — 장애인 노트북 브라우저가 자기 카메라 프레임을 올린다
  POST /say           {"text": ...}  확정 문장
  POST /typing        {"text": ...}  입력 중 초안 (저장하지 않음)
  GET  /messages?since=N&draft=...  새 문장이나 초안 변화가 있을 때까지 최대 long_poll_s 초 기다린다

방·입장 (2026-11-09, 2차 멘토링 "맥을 서버로": 방 만들기·입장을 웹으로)
  GET  /host          호스트 페이지 — 이 맥(루프백)에서만 열린다. 방 이름·PIN 을 정해 시작, QR·주소·접속자 수, 종료
  GET  /host/status   호스트용 상태 JSON (PIN 포함) / GET /host/qr.svg 입장 주소 QR
  POST /host/start    {"name","pin"} 방 만들기 → 파이프라인 시작 신호 / POST /host/end 종료 신호
  GET  /join          입장 페이지 (PIN 입력) / POST /join {"pin"} → 쿠키 발급
  GET  /room          공개 상태 JSON {"name","state","input"}  state: lobby | live | ended
  GET/POST /leave     방 나가기 — 쿠키를 지운다 (GET 은 /join 으로 돌려보냄). 참가자 화면의 [나가기] 가 카메라·마이크를 끄고 부른다
판정 입력 (2026-11-10, 모임 1 결정): 호스트가 방을 만들 때 "이 맥의 카메라·마이크"(기본) 또는 "메시지 화면 참가자 기기" 를 고른다.
  참가자 기기면 /hearing 브라우저가 자기 카메라·마이크를 올리고 파이프라인이 그것을 판정한다 (src/relay/remote_input.py).
  POST /input/video   image/jpeg (relay.input_fps) / POST /input/audio  16kHz int16 PCM + X-Glitter-Seq(첫 샘플 번호)
  GET  /input/worklet.js  브라우저 오디오 워크렛 (리샘플·int16 변환)
  위 외 모든 경로는 쿠키(또는 루프백)가 있어야 한다. HTML 은 /join 으로 돌려보내고, API 는 401.

브라우저는 http:// 에서 카메라를 못 켜므로(localhost 제외) 기본 HTTPS 다. 자체 서명 인증서를 ~/.cache/glitter/relay 에 만들어 쓰고,
첫 접속 때 브라우저 경고를 한 번 통과한다 (relay.https: false 로 끄면 장애인 쪽 카메라는 안 나온다).

프레임 루프는 publish() 로 최신 프레임만 슬롯에 복사한다. JPEG 인코딩·전송은 별도 스레드가 맡는다
(개발 규칙: 프레임 루프 안에서 네트워크 호출 금지).
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from .remote_input import RemoteInput

PAGES = Path(__file__).resolve().parent / 'pages'
DEFAULTS = {
    'port': 8765,
    'https': True,
    'jpeg_quality': 70,
    'stream_fps': 15,
    'cam_fps': 10,
    'cam_quality': 0.7,
    'message_font_px': 44,
    'long_poll_s': 20,
    'input': 'mac',           # 판정 입력 기본값: mac(이 맥의 카메라·마이크) | remote(메시지 화면 참가자 기기)
    'input_fps': 25,          # 참가자 기기가 올리는 영상 fps (판정 모델은 25fps 격자)
    'input_quality': 0.6,     # 그 JPEG 화질(0~1)
    'input_width': 960,       # 그 영상 폭(px). 1:1 이라 얼굴이 크다. 720p 는 학교 Wi-Fi 에서 25fps 가 버겁다
    'input_audio_ms': 100,    # 소리 청크 길이(ms)
    'input_inflight': 3,      # 영상 업로드 동시 요청 수. 1 이면 한 장 응답 뒤 다음 장(같은 Wi-Fi 면 충분). --tunnel 은 왕복 60~180ms 라 3 이상이어야 25fps
}
INPUT_MODES = ('mac', 'remote')
CERT_DIR = Path('~/.cache/glitter/relay').expanduser()
COOKIE = 'glitter_room'
PIN_MIN, PIN_MAX = 4, 8
ROOM_NAME_MAX = 40
AUTH_PATHS_HTML = ('/', '/hearing')          # 미인증이면 /join 으로 보낸다


def validate_relay_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """config.yaml relay 절. 없는 키는 기본값."""
    section = config.get('relay') or {}
    if not isinstance(section, Mapping):
        raise ValueError('config.yaml의 relay 절은 매핑이어야 합니다.')
    settings = dict(DEFAULTS)
    settings.update(section)
    for key in ('port', 'jpeg_quality', 'stream_fps', 'cam_fps', 'cam_quality', 'message_font_px', 'long_poll_s',
                'input_fps', 'input_quality', 'input_width', 'input_audio_ms', 'input_inflight'):
        value = settings[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f'config.yaml의 relay.{key}는 양수여야 합니다.')
    if not 1 <= settings['jpeg_quality'] <= 100:
        raise ValueError('config.yaml의 relay.jpeg_quality는 1~100 이어야 합니다.')
    if not 0 < settings['cam_quality'] <= 1:
        raise ValueError('config.yaml의 relay.cam_quality는 0 초과 1 이하여야 합니다.')
    if not isinstance(settings['https'], bool):
        raise ValueError('config.yaml의 relay.https는 true 또는 false여야 합니다.')
    if settings['input'] not in INPUT_MODES:
        raise ValueError(f'config.yaml의 relay.input은 {" 또는 ".join(INPUT_MODES)} 여야 합니다.')
    if not 0 < settings['input_quality'] <= 1:
        raise ValueError('config.yaml의 relay.input_quality는 0 초과 1 이하여야 합니다.')
    if settings['input_audio_ms'] > 1000:
        raise ValueError('config.yaml의 relay.input_audio_ms는 1000 이하여야 합니다.')
    settings['input_width'] = int(settings['input_width'])
    settings['input_audio_ms'] = int(settings['input_audio_ms'])
    settings['input_inflight'] = int(settings['input_inflight'])
    settings['port'] = int(settings['port'])
    settings['jpeg_quality'] = int(settings['jpeg_quality'])
    settings['message_font_px'] = int(settings['message_font_px'])
    return settings


def _is_clat(addr: str) -> bool:
    """192.0.0.0/29 — IPv6 전용 망(아이폰 핫스팟 등)에서 macOS 가 쓰는 내부 변환 주소. 다른 기기는 못 들어온다."""
    return addr.startswith('192.0.0.')


def _reachable(addr: str) -> bool:
    """같은 네트워크의 다른 기기가 칠 만한 주소만: 사설 IPv4(핫스팟·공유기) 또는 전역 IPv6. 루프백·링크로컬·CLAT·공인 IPv4 제외."""
    try:
        ip = ipaddress.ip_address(addr.split('%')[0])
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or '%' in addr:
        return False
    if ip.version == 4:
        return ip.is_private and not _is_clat(addr)
    return ip.is_global


def local_addresses() -> list[str]:
    """다른 노트북이 접속할 수 있는 이 기기의 주소 후보. Bonjour 이름(.local) 을 먼저 둔다 — IPv4/IPv6 어느 망이든 통한다."""
    found: list[str] = []
    host = socket.gethostname()
    if host:
        found.append(host if host.endswith('.local') else f'{host.split(".")[0]}.local')
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('10.255.255.255', 1))     # 패킷은 보내지 않는다. 경로 선택만
            addr = probe.getsockname()[0]
            if _reachable(addr):
                found.append(addr)
    except OSError:
        pass
    try:
        for family in (socket.AF_INET, socket.AF_INET6):
            for info in socket.getaddrinfo(host, None, family):
                addr = info[4][0]
                if not _reachable(addr):
                    continue
                text = f'[{addr}]' if ':' in addr else addr
                if text not in found:
                    found.append(text)
    except OSError:
        pass
    return found


def ensure_certificate(cert_dir: Path = CERT_DIR) -> tuple[Path, Path]:
    """자체 서명 인증서(10년). 없으면 openssl 로 만든다. macOS 는 /usr/bin/openssl(LibreSSL) 이 항상 있다."""
    cert, key = cert_dir / 'cert.pem', cert_dir / 'key.pem'
    if cert.is_file() and key.is_file():
        return cert, key
    cert_dir.mkdir(parents=True, exist_ok=True)
    openssl = shutil.which('openssl') or '/usr/bin/openssl'
    proc = subprocess.run(
        [openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '3650',
         '-keyout', str(key), '-out', str(cert), '-subj', '/CN=glitter-relay',
         '-addext', 'subjectAltName=DNS:localhost,DNS:*.local,IP:127.0.0.1'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or not cert.is_file():
        raise RuntimeError('자체 서명 인증서 생성 실패. config relay.https: false 로 끄거나 openssl 을 확인하세요: '
                           + proc.stderr.decode(errors='ignore')[-300:])
    return cert, key


class _JpegSlot:
    """최신 JPEG 한 장과 순번. 송출 핸들러는 wait() 로 다음 장을 기다린다."""

    def __init__(self):
        self._cv = threading.Condition()
        self.data: bytes | None = None
        self.seq = 0

    def set(self, data: bytes) -> None:
        with self._cv:
            self.data = data
            self.seq += 1
            self._cv.notify_all()

    def wait(self, after_seq: int, timeout: float = 1.0) -> tuple[int, bytes | None]:
        with self._cv:
            if self.seq <= after_seq:
                self._cv.wait(timeout=timeout)
            if self.seq <= after_seq:
                return after_seq, None
            return self.seq, self.data

    def wake(self) -> None:
        with self._cv:
            self._cv.notify_all()


class RelayServer:
    """합성 프레임 송출 + 장애인 카메라 중계 + 타이핑 문장 수신. start()/stop() 은 루프 밖에서, publish() 는 루프 안에서."""

    def __init__(self, settings: Mapping[str, Any], log_path: str | Path | None = None):
        self.settings = dict(settings)
        self.log_path = Path(log_path) if log_path else None
        self._frame: np.ndarray | None = None
        self._frame_cv = threading.Condition()
        self.glitter = _JpegSlot()      # 비장애인 카메라 + 테두리·자막 합성 (파이프라인 → 인코더)
        self.camera = _JpegSlot()       # 장애인 노트북 카메라 (브라우저 → POST /camera)
        self._messages: list[dict[str, Any]] = []
        self._draft = ''
        self._msg_cv = threading.Condition()
        self._stop = threading.Event()
        self._started = time.time()
        self._log = None
        self._encoder: threading.Thread | None = None
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self.scheme = 'https' if self.settings['https'] else 'http'
        self.encoded = 0
        # 방: 호스트(이 맥)가 이름·PIN 을 정하면 live. 뷰어는 PIN 으로 쿠키 토큰을 받는다.
        self.room_name = ''
        self.room_state = 'lobby'                 # lobby | live | ended
        self._pin: str | None = None
        self._token: str | None = None
        self.suggested_pin = f'{secrets.randbelow(10000):04d}'
        self.start_requested = threading.Event()  # 호스트가 방을 만들었다 → 파이프라인 시작
        self.end_requested = threading.Event()    # 호스트가 종료를 눌렀다
        self.trust_loopback = True                # 루프백 요청은 호스트로 본다 (테스트에서 끈다)
        # 인터넷 어디서나 입장 (--tunnel, src/relay/tunnel.py). 공개 주소가 있으면 QR·입장 주소 목록의 첫 줄이 된다.
        self.public_url: str | None = None        # 예: https://abc-def.trycloudflare.com (끝에 / 없음)
        self.tunnel = None                        # Tunnel 객체. stop() 이 같이 끝낸다
        self._viewers = 0
        self._viewers_lock = threading.Lock()
        # 판정 입력: 호스트가 방을 만들 때 고른다. remote 면 /hearing 브라우저가 카메라·마이크를 올린다.
        self.input_mode = self.settings['input']
        self.input = RemoteInput(audio_chunk_s=self.settings['input_audio_ms'] / 1000)
        for name in ('deaf', 'hearing', 'join', 'host'):
            self.page(name)      # 시작 시 존재 확인
        self.worklet_js()

    @staticmethod
    def page(name: str) -> str:
        """페이지는 요청마다 읽는다. 파이프라인을 재시작하지 않고 브라우저 새로고침만으로 수정이 반영된다 (수 KB)."""
        return (PAGES / f'{name}.html').read_text(encoding='utf-8')

    @staticmethod
    def worklet_js() -> bytes:
        return (PAGES / 'input-worklet.js').read_bytes()

    # ----- 수명 -----
    def start(self) -> None:
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log = open(self.log_path, 'a', encoding='utf-8')
        relay = self

        class Handler(_Handler):
            server_relay = relay

        # IPv6 소켓 하나로 IPv4 도 받는다(macOS 기본 dual-stack). 아이폰 핫스팟처럼 IPv6 전용 망에서 .local 접속이 되려면 필수.
        ThreadingHTTPServer.address_family = socket.AF_INET6
        self._server = ThreadingHTTPServer(('::', self.settings['port']), Handler)
        self._server.daemon_threads = True
        self.scheme = 'http'
        if self.settings['https']:
            cert, key = ensure_certificate()
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            self._server.socket = ctx.wrap_socket(self._server.socket, server_side=True)
            self.scheme = 'https'
        self._server_thread = threading.Thread(target=self._server.serve_forever, name='relay-http', daemon=True)
        self._server_thread.start()
        self._encoder = threading.Thread(target=self._encode_loop, name='relay-encoder', daemon=True)
        self._encoder.start()

    def stop(self) -> None:
        self._stop.set()
        with self._frame_cv:
            self._frame_cv.notify_all()
        self.glitter.wake()
        self.camera.wake()
        self.input.wake()
        with self._msg_cv:
            self._msg_cv.notify_all()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self.tunnel is not None:
            self.tunnel.stop()
        if self._encoder:
            self._encoder.join(timeout=2)
        if self._log:
            self._log.close()
            self._log = None

    def urls(self) -> list[tuple[str, str]]:
        """(장애인용 주소, 비장애인용 주소) 후보 목록."""
        port = self.settings['port']
        scheme = getattr(self, 'scheme', 'https' if self.settings['https'] else 'http')
        found = [(f'{scheme}://{a}:{port}/', f'{scheme}://{a}:{port}/hearing') for a in local_addresses()]
        if self.public_url:
            found.insert(0, (f'{self.public_url}/', f'{self.public_url}/hearing'))
        return found

    # ----- 프레임 루프 쪽 -----
    def publish(self, frame: np.ndarray) -> None:
        """최신 프레임을 슬롯에 복사한다. 밀린 프레임은 버린다 (복사 1회, 720p 기준 1ms 미만)."""
        with self._frame_cv:
            self._frame = frame.copy()
            self._frame_cv.notify()

    def _encode_loop(self) -> None:
        interval = 1.0 / float(self.settings['stream_fps'])
        params = [int(cv2.IMWRITE_JPEG_QUALITY), self.settings['jpeg_quality']]
        last = 0.0
        while not self._stop.is_set():
            wait = interval - (time.perf_counter() - last)
            if wait > 0:
                time.sleep(wait)                 # 주기를 먼저 채우고 나서 최신 장을 집는다 (집은 뒤 자면 그만큼 묵은 장이 나간다)
            with self._frame_cv:
                while self._frame is None and not self._stop.is_set():
                    self._frame_cv.wait(timeout=0.5)
                frame, self._frame = self._frame, None
            if frame is None:
                continue
            ok, buf = cv2.imencode('.jpg', frame, params)
            last = time.perf_counter()
            if not ok:
                continue
            self.glitter.set(buf.tobytes())
            self.encoded += 1

    # ----- 방 -----
    @staticmethod
    def valid_pin(pin: Any) -> bool:
        return isinstance(pin, str) and pin.isdigit() and PIN_MIN <= len(pin) <= PIN_MAX

    def create_room(self, name: Any, pin: Any, input_mode: Any = None) -> dict[str, Any]:
        """호스트가 방을 만든다. 이미 live 면 이름·PIN·입력을 바꾸지 않고 그대로 둔다."""
        if not self.valid_pin(pin):
            raise ValueError(f'PIN 은 숫자 {PIN_MIN}~{PIN_MAX}자리여야 합니다.')
        if input_mode is not None and input_mode not in INPUT_MODES:
            raise ValueError(f'판정 입력은 {" 또는 ".join(INPUT_MODES)} 여야 합니다.')
        if self.room_state == 'ended':
            raise ValueError('이미 종료된 방입니다. 프로그램을 다시 실행하세요.')
        if self.room_state == 'live':
            return self.status(host=True)
        name = (name if isinstance(name, str) else '').strip() or 'Glitter'
        self.room_name = name[:ROOM_NAME_MAX]
        self._pin = pin
        self._token = secrets.token_urlsafe(24)
        if input_mode is not None:
            self.input_mode = input_mode
        self.room_state = 'live'
        self.start_requested.set()
        return self.status(host=True)

    def end_room(self) -> None:
        self.room_state = 'ended'
        self.end_requested.set()
        self.start_requested.set()     # 대기 중이던 호출자도 깨운다

    def check_pin(self, pin: Any) -> bool:
        return (self._pin is not None and isinstance(pin, str)
                and hmac.compare_digest(pin.encode('utf-8'), self._pin.encode('utf-8')))

    def token_ok(self, token: Any) -> bool:
        return (self._token is not None and isinstance(token, str)
                and hmac.compare_digest(token.encode('utf-8'), self._token.encode('utf-8')))

    def issue_token(self) -> str:
        assert self._token is not None
        return self._token

    def join_url(self) -> str:
        """QR 에 넣을 입장 주소. 공개 주소(--tunnel)가 있으면 그것. 없으면 폰이 .local 을 못 푸는 경우가 많아 숫자 IPv4 를 우선한다."""
        if self.public_url:
            return f'{self.public_url}/join'
        addrs = local_addresses()
        numeric = [a for a in addrs if a and a[0].isdigit()]
        host = (numeric or addrs or ['localhost'])[0]
        return f'{self.scheme}://{host}:{self.settings["port"]}/join'

    def qr_svg(self, text: str) -> bytes:
        import qrcode
        import qrcode.image.svg as svg
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(text)
        return qr.make_image(image_factory=svg.SvgPathImage).to_string()

    def viewer_delta(self, delta: int) -> None:
        with self._viewers_lock:
            self._viewers += delta

    def status(self, host: bool = False) -> dict[str, Any]:
        info: dict[str, Any] = {'name': self.room_name, 'state': self.room_state, 'input': self.input_mode}
        if host:
            port = self.settings['port']
            urls = [f'{self.scheme}://{a}:{port}/join' for a in local_addresses()]
            if self.public_url:
                urls.insert(0, f'{self.public_url}/join')
            info.update(pin=self._pin, suggested_pin=self.suggested_pin, viewers=self._viewers,
                        input_stats=self.input.stats(),
                        join_url=self.join_url(), public_url=self.public_url,
                        tunnel_alive=(self.tunnel.alive() if self.tunnel is not None else None),
                        urls=urls,
                        messages=len(self._messages), uptime_s=round(time.time() - self._started, 1))
        return info

    # ----- 핸들러 쪽 -----
    def add_message(self, text: str) -> dict[str, Any]:
        text = text.strip()
        with self._msg_cv:
            item = {'id': len(self._messages) + 1, 't': round(time.time() - self._started, 2),
                    'epoch': round(time.time(), 3), 'text': text}
            self._messages.append(item)
            self._draft = ''
            if self._log:
                self._log.write(json.dumps(item, ensure_ascii=False) + '\n')
                self._log.flush()
            self._msg_cv.notify_all()
        return item

    def set_draft(self, text: str) -> None:
        with self._msg_cv:
            if text != self._draft:
                self._draft = text
                self._msg_cv.notify_all()

    def messages_since(self, since: int, draft_seen: str | None) -> dict[str, Any]:
        """since 이후 문장이나 초안 변화가 생길 때까지 long_poll_s 까지 기다린다."""
        deadline = time.monotonic() + float(self.settings['long_poll_s'])
        with self._msg_cv:
            while not self._stop.is_set():
                fresh = [m for m in self._messages if m['id'] > since]
                draft_changed = draft_seen is not None and draft_seen != self._draft
                if fresh or draft_changed:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._msg_cv.wait(timeout=remaining)
            fresh = [m for m in self._messages if m['id'] > since]
            return {'messages': fresh, 'draft': self._draft, 'last': len(self._messages)}


class _Handler(BaseHTTPRequestHandler):
    server_relay: RelayServer
    protocol_version = 'HTTP/1.1'

    def log_message(self, format, *args):        # 요청 로그로 터미널을 덮지 않는다
        pass

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def _page(self, name: str, extra_headers: Mapping[str, str] | None = None) -> None:
        st = self.server_relay.settings
        html = self.server_relay.page(name)
        relay = self.server_relay
        for key, value in (('__FONT_PX__', st['message_font_px']), ('__CAM_FPS__', st['cam_fps']), ('__CAM_QUALITY__', st['cam_quality']),
                           ('__INPUT_MODE__', relay.input_mode), ('__INPUT_DEFAULT__', st['input']),
                           ('__INPUT_FPS__', st['input_fps']), ('__INPUT_QUALITY__', st['input_quality']),
                           ('__INPUT_WIDTH__', st['input_width']), ('__INPUT_AUDIO_MS__', st['input_audio_ms']),
                           ('__INPUT_INFLIGHT__', st['input_inflight'])):
            html = html.replace(key, str(value))
        body = html.encode('utf-8')
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()

    # ----- 방 인증 -----
    def _is_local(self) -> bool:
        """이 맥에서 온 요청인가(호스트). 루프백 IPv4/IPv6, IPv6 소켓의 IPv4 매핑 포함.

        터널(--tunnel)을 지나온 요청도 127.0.0.1 에서 오지만 호스트가 아니다. Cloudflare 가 붙이는 원래 주소 헤더가
        있으면 외부로 본다. 헤더는 신뢰를 빼는 쪽으로만 쓰므로 외부 기기가 흉내 내도 얻는 것이 없다."""
        if not self.server_relay.trust_loopback:
            return False
        if self.headers.get('Cf-Connecting-Ip') or self.headers.get('X-Forwarded-For'):
            return False
        addr = (self.client_address[0] or '').split('%')[0]
        return addr in ('127.0.0.1', '::1') or addr.startswith('::ffff:127.')

    def _cookie_token(self) -> str | None:
        raw = self.headers.get('Cookie')
        if not raw:
            return None
        try:
            jar = SimpleCookie(raw)
        except Exception:
            return None
        morsel = jar.get(COOKIE)
        return morsel.value if morsel else None

    def _authorized(self) -> bool:
        return self._is_local() or self.server_relay.token_ok(self._cookie_token())

    def _cookie_header(self, token: str) -> str:
        secure = '; Secure' if self.server_relay.scheme == 'https' else ''
        return f'{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax{secure}'

    def _cookie_clear_header(self) -> str:
        secure = '; Secure' if self.server_relay.scheme == 'https' else ''
        return f'{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure}'

    def _leave(self, redirect: bool) -> None:
        """방 나가기: 이 브라우저의 쿠키만 지운다 (토큰은 방 공용이라 서버 쪽에서는 무효화하지 않는다)."""
        if redirect:
            self.send_response(HTTPStatus.FOUND)
            self.send_header('Location', '/join')
            body = b''
        else:
            self.send_response(HTTPStatus.OK)
            body = b'{"ok": true}'
            self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Set-Cookie', self._cookie_clear_header())
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _deny_html(self) -> None:
        self._redirect('/join?next=' + self.path)

    def _deny_api(self) -> None:
        self._send_json({'error': 'join required'}, HTTPStatus.UNAUTHORIZED)

    def do_GET(self):
        url = urlparse(self.path)
        relay = self.server_relay
        # 공개
        if url.path == '/room':
            return self._send_json(relay.status())
        if url.path == '/leave':
            return self._leave(redirect=True)
        if url.path == '/join':
            if self._authorized() and relay.room_state == 'live':
                query = parse_qs(url.query)
                nxt = query.get('next', ['/'])[0]
                return self._redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') else '/')
            return self._page('join')
        # 호스트 (이 맥에서만)
        if url.path.startswith('/host'):
            if not self._is_local():
                return self._send(HTTPStatus.FORBIDDEN, '호스트 페이지는 파이프라인을 실행한 컴퓨터에서만 열 수 있습니다.'.encode('utf-8'), 'text/plain; charset=utf-8')
            if url.path == '/host':
                return self._page('host')
            if url.path == '/host/status':
                return self._send_json(relay.status(host=True))
            if url.path == '/host/qr.svg':
                return self._send(HTTPStatus.OK, relay.qr_svg(relay.join_url()), 'image/svg+xml')
            return self._send(HTTPStatus.NOT_FOUND, b'not found', 'text/plain')
        # 방 안
        if not self._authorized():
            return self._deny_html() if url.path in AUTH_PATHS_HTML else self._deny_api()
        if url.path == '/':
            return self._page('deaf')
        if url.path == '/hearing':
            return self._page('hearing')
        if url.path == '/input/worklet.js':
            return self._send(HTTPStatus.OK, relay.worklet_js(), 'text/javascript; charset=utf-8')
        if url.path == '/messages':
            query = parse_qs(url.query, keep_blank_values=True)   # draft= (빈 초안) 도 '본 값' 으로 취급
            try:
                since = int(query.get('since', ['0'])[0])
            except ValueError:
                since = 0
            draft = query.get('draft', [None])[0]
            return self._send_json(self.server_relay.messages_since(since, draft))
        if url.path == '/stream':
            relay.viewer_delta(+1)
            try:
                return self._stream(relay.glitter)
            finally:
                relay.viewer_delta(-1)
        if url.path == '/camera-stream':
            return self._stream(self.server_relay.camera)
        self._send(HTTPStatus.NOT_FOUND, b'not found', 'text/plain')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        relay = self.server_relay
        if self.path == '/leave':
            return self._leave(redirect=False)
        if self.path in ('/join', '/host/start', '/host/end'):
            try:
                payload = json.loads(raw.decode('utf-8')) if raw else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self._send_json({'error': 'invalid json'}, HTTPStatus.BAD_REQUEST)
            if not isinstance(payload, dict):
                payload = {}
            if self.path == '/join':
                if relay.room_state != 'live':
                    return self._send_json({'error': '방이 아직 열리지 않았습니다.', 'state': relay.room_state}, HTTPStatus.CONFLICT)
                if not relay.check_pin(payload.get('pin')):
                    time.sleep(1.0)                     # 무차별 대입을 느리게
                    return self._send_json({'error': 'PIN 이 틀립니다.'}, HTTPStatus.FORBIDDEN)
                body = json.dumps({'ok': True, 'name': relay.room_name}, ensure_ascii=False).encode('utf-8')
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Set-Cookie', self._cookie_header(relay.issue_token()))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return self.wfile.write(body)
            if not self._is_local():
                return self._send_json({'error': 'host only'}, HTTPStatus.FORBIDDEN)
            if self.path == '/host/start':
                try:
                    return self._send_json(relay.create_room(payload.get('name'), payload.get('pin'), payload.get('input')))
                except ValueError as exc:
                    return self._send_json({'error': str(exc)}, HTTPStatus.BAD_REQUEST)
            relay.end_room()
            return self._send_json(relay.status(host=True))
        if not self._authorized():
            return self._deny_api()
        if self.path == '/camera':
            if raw[:2] != b'\xff\xd8':
                return self._send_json({'error': 'jpeg expected'}, HTTPStatus.BAD_REQUEST)
            self.server_relay.camera.set(raw)
            return self._send_json({'ok': True})
        # 판정 입력 (참가자 기기). 모드가 mac 이어도 받기는 한다 — 호스트가 중간에 바꿀 일은 없지만 거부할 이유도 없다.
        if self.path == '/input/video':
            if raw[:2] != b'\xff\xd8':
                return self._send_json({'error': 'jpeg expected'}, HTTPStatus.BAD_REQUEST)
            try:
                captured = float(self.headers.get('X-Glitter-T') or '')     # 브라우저 촬영 시각(초). 동시 전송 때 순서 역전 판별
            except ValueError:
                captured = None
            return self._send_json({'seq': relay.input.put_video(raw, captured)})
        if self.path == '/input/audio':
            try:
                seq = int(self.headers.get('X-Glitter-Seq') or '')
            except ValueError:
                return self._send_json({'error': 'X-Glitter-Seq (첫 샘플 번호) 가 필요합니다'}, HTTPStatus.BAD_REQUEST)
            if seq < 0 or not raw or len(raw) % 2 or len(raw) > 64000:
                return self._send_json({'error': '16kHz int16 PCM 2초 이하여야 합니다'}, HTTPStatus.BAD_REQUEST)
            relay.input.put_audio(seq, raw)
            return self._send_json({'ok': True})
        try:
            payload = json.loads(raw.decode('utf-8')) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._send_json({'error': 'invalid json'}, HTTPStatus.BAD_REQUEST)
        text = payload.get('text', '') if isinstance(payload, dict) else ''
        if not isinstance(text, str):
            return self._send_json({'error': 'text must be string'}, HTTPStatus.BAD_REQUEST)
        if self.path == '/say':
            if not text.strip():
                return self._send_json({'error': 'empty'}, HTTPStatus.BAD_REQUEST)
            return self._send_json(self.server_relay.add_message(text))
        if self.path == '/typing':
            self.server_relay.set_draft(text[:500])
            return self._send_json({'ok': True})
        self._send(HTTPStatus.NOT_FOUND, b'not found', 'text/plain')

    def _stream(self, slot: _JpegSlot):
        boundary = 'glitterframe'
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', f'multipart/x-mixed-replace; boundary={boundary}')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        seq = 0
        relay = self.server_relay
        try:
            while not relay._stop.is_set():
                seq, jpeg = slot.wait(seq)
                if jpeg is None:
                    continue
                self.wfile.write(f'--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n'.encode('ascii'))
                self.wfile.write(jpeg)
                self.wfile.write(b'\r\n')
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
