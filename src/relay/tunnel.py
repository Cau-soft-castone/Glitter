"""Cloudflare Quick Tunnel — 다른 인터넷에 있는 기기도 방에 들어오게 한다 (2026-11-19).

같은 Wi-Fi 가 아니면 맥의 사설 주소(10.x, .local)에 닿을 수 없다. `cloudflared tunnel --url ...` 를 자식 프로세스로 띄우면
Cloudflare 가 임시 공개 주소(https://<무작위>.trycloudflare.com)를 내주고, 그 주소로 온 요청을 이 맥의 중계 서버로 넘긴다.
참가 기기에는 아무것도 깔지 않는다. 맥에만 `brew install cloudflared`. 계정·로그인 없음.

주의:
- 터널을 지나온 요청은 서버에 127.0.0.1 에서 온 것으로 보인다. 그래서 server.py `_is_local` 은 Cloudflare 가 붙이는
  `Cf-Connecting-Ip` / `X-Forwarded-For` 헤더가 있으면 호스트로 보지 않는다. 이걸 빼먹으면 인터넷의 아무나 /host 를 연다.
- 중계 서버는 자체 서명 HTTPS 라 `--no-tls-verify` 로 연결한다. 브라우저 쪽은 Cloudflare 정식 인증서라 경고가 없다.
- 영상·소리가 Cloudflare 를 한 번 거치므로 같은 Wi-Fi 직결보다 지연이 늘어난다. 표시 지연(NFR-03)은 실측할 것.
- 새 공개 주소는 DNS 에 퍼지기까지 11/19 실측 약 20초. 그 전에 조회하면 "없는 주소" 응답이 60초(SOA TTL) 캐시돼 그동안 못 들어간다.
  그래서 start() 는 dig 로(캐시를 안 거침) 주소가 풀릴 때까지 기다린 뒤 돌려준다. 참가자가 QR 을 찍는 시점에는 열려 있도록.
"""
from __future__ import annotations

import atexit
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

PUBLIC_URL_RE = re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com')
CANDIDATES = ('/opt/homebrew/bin/cloudflared', '/usr/local/bin/cloudflared')   # 터미널 PATH 에 brew 가 없을 때
INSTALL_HINT = 'cloudflared 가 없습니다. 맥에서 `brew install cloudflared` 뒤 다시 실행하세요 (참가 기기는 설치 불필요).'


def find_cloudflared() -> str | None:
    found = shutil.which('cloudflared')
    if found:
        return found
    for path in CANDIDATES:
        if Path(path).exists():
            return path
    return None


class Tunnel:
    """cloudflared 자식 프로세스. start() 가 공개 주소를 돌려주고, stop() 이 끝낸다."""

    def __init__(self, port: int, https: bool, timeout_s: float = 45.0, binary: str | None = None,
                 dns_wait_s: float = 90.0):
        self.port = port
        self.https = https
        self.timeout_s = timeout_s
        self.dns_wait_s = dns_wait_s             # 0 이면 DNS 전파를 기다리지 않는다 (테스트)
        self.dns_ready = False                   # 시스템 DNS 에서 풀린 것을 확인했는가
        self.binary = binary or find_cloudflared()
        self.public_url: str | None = None
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._found = threading.Event()
        self.last_lines: list[str] = []          # 실패 원인 보고용 (최근 20줄)

    def start(self) -> str:
        if not self.binary:
            raise RuntimeError(INSTALL_HINT)
        origin = f'{"https" if self.https else "http"}://127.0.0.1:{self.port}'
        cmd = [self.binary, 'tunnel', '--url', origin]
        if self.https:
            cmd.append('--no-tls-verify')         # 중계 서버의 자체 서명 인증서
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                      encoding='utf-8', errors='replace')
        self._reader = threading.Thread(target=self._read_stderr, name='relay-tunnel', daemon=True)
        self._reader.start()
        atexit.register(self.stop)               # 파이프라인이 예외로 죽어도 cloudflared 를 남기지 않는다
        deadline = time.monotonic() + self.timeout_s
        while not self._found.wait(0.2):
            if self._proc.poll() is not None:
                raise RuntimeError('cloudflared 가 종료됐습니다:\n' + '\n'.join(self.last_lines))
            if time.monotonic() > deadline:
                self.stop()
                raise RuntimeError(f'{self.timeout_s:.0f}초 안에 공개 주소를 받지 못했습니다 (인터넷 연결 확인):\n'
                                   + '\n'.join(self.last_lines))
        assert self.public_url is not None
        self.dns_ready = self._wait_dns(self.public_url[len('https://'):])
        return self.public_url

    def _wait_dns(self, host: str) -> bool:
        """주소가 풀릴 때까지 기다린다. 못 기다리면 False.

        1) dig 로 시스템 DNS 서버와 8.8.8.8 에 직접 묻는다 (mDNSResponder 캐시 우회). Cloudflare 네임서버마다 전파 시점이 달라
           한쪽만 풀리는 때가 있어 둘 다 확인한다. 2) 그 뒤 실제 시스템 조회(getaddrinfo)가 될 때까지 기다린다 — 그래도
           첫 조회가 실패하면 60초 음성 캐시가 남으므로 3초마다 다시 본다."""
        if self.dns_wait_s <= 0:
            return False
        deadline = time.monotonic() + self.dns_wait_s
        if shutil.which('dig'):
            pending = {None, '8.8.8.8'}
            while pending and time.monotonic() < deadline:
                for server in list(pending):
                    if self._dig(host, server):
                        pending.discard(server)
                if pending:
                    if not self.alive():
                        return False
                    time.sleep(3)
            time.sleep(2)                        # 권위 서버가 풀린 직후 리졸버 전파 여유
        while time.monotonic() < deadline:
            try:
                socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
                return True
            except OSError:
                if not self.alive():
                    return False
                time.sleep(3)
        return False

    @staticmethod
    def _dig(host: str, server: str | None) -> bool:
        cmd = ['dig', '+short', '+time=2', '+tries=1'] + ([f'@{server}'] if server else []) + [host]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=8).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return False
        return bool(out) and not out.startswith(';')

    def _read_stderr(self) -> None:
        """공개 주소를 찾은 뒤에도 계속 읽어 파이프가 차서 cloudflared 가 멈추는 일을 막는다."""
        assert self._proc is not None and self._proc.stderr is not None
        stderr = self._proc.stderr
        with stderr:                                 # 프로세스가 끝나 EOF 가 오면 여기서 닫는다
            for line in stderr:
                line = line.rstrip()
                self.last_lines.append(line)
                del self.last_lines[:-20]
                if self.public_url is None:
                    match = PUBLIC_URL_RE.search(line)
                    if match:
                        self.public_url = match.group(0)
                        self._found.set()

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if self._reader is not None:
            self._reader.join(timeout=2)
