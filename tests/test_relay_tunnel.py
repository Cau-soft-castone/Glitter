"""--tunnel: cloudflared 출력에서 공개 주소를 집어내고, 없거나 죽으면 바로 실패한다. 가짜 cloudflared(파이썬 스크립트)로 검증."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from relay.tunnel import PUBLIC_URL_RE, Tunnel

BANNER = """2026-11-19T10:00:00Z INF Thank you for trying Cloudflare Tunnel.
2026-11-19T10:00:01Z INF Requesting new quick Tunnel on trycloudflare.com...
2026-11-19T10:00:02Z INF +--------------------------------------------------------------------------------------------+
2026-11-19T10:00:02Z INF |  Your quick Tunnel has been created! Visit it at (it may take some time to be reachable):  |
2026-11-19T10:00:02Z INF |  https://lamp-hollow-sheep-rated.trycloudflare.com                                          |
2026-11-19T10:00:02Z INF +--------------------------------------------------------------------------------------------+
"""


def fake_binary(tmp, body):
    path = Path(tmp) / 'cloudflared'
    path.write_text('#!' + sys.executable + '\nimport sys, time\n' + body, encoding='utf-8')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class TunnelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_regex_picks_trycloudflare_host(self):
        self.assertEqual(PUBLIC_URL_RE.search(BANNER).group(0), 'https://lamp-hollow-sheep-rated.trycloudflare.com')
        self.assertIsNone(PUBLIC_URL_RE.search('https://example.com/join'))

    def test_start_returns_public_url_and_stop_kills(self):
        binary = fake_binary(self.tmp.name, (
            'sys.stderr.write(' + repr(BANNER) + '); sys.stderr.flush()\n'
            'sys.stderr.write("tail\\n" * 5000); sys.stderr.flush()\n'     # 파이프가 차도 멈추지 않는지
            'time.sleep(60)\n'))
        tunnel = Tunnel(8765, https=True, timeout_s=10, binary=binary, dns_wait_s=0)
        self.assertEqual(tunnel.start(), 'https://lamp-hollow-sheep-rated.trycloudflare.com')
        self.assertFalse(tunnel.dns_ready)       # dns_wait_s=0 이면 기다리지 않는다
        self.assertEqual(tunnel.public_url, 'https://lamp-hollow-sheep-rated.trycloudflare.com')
        self.assertTrue(tunnel.alive())
        tunnel.stop()
        self.assertFalse(tunnel.alive())
        tunnel.stop()      # 두 번 불러도 조용

    def test_missing_binary_hints_install(self):
        tunnel = Tunnel(8765, https=True, binary=None)
        tunnel.binary = None
        with self.assertRaisesRegex(RuntimeError, 'brew install cloudflared'):
            tunnel.start()

    def test_exit_before_url_fails_with_output(self):
        binary = fake_binary(self.tmp.name, 'sys.stderr.write("ERR failed to connect\\n"); sys.exit(1)\n')
        tunnel = Tunnel(8765, https=False, timeout_s=10, binary=binary, dns_wait_s=0)
        with self.assertRaisesRegex(RuntimeError, 'failed to connect'):
            tunnel.start()

    def test_timeout_without_url(self):
        binary = fake_binary(self.tmp.name, 'sys.stderr.write("INF waiting\\n"); sys.stderr.flush(); time.sleep(60)\n')
        tunnel = Tunnel(8765, https=False, timeout_s=1, binary=binary, dns_wait_s=0)
        with self.assertRaisesRegex(RuntimeError, '공개 주소를 받지 못했습니다'):
            tunnel.start()
        self.assertFalse(tunnel.alive())


if __name__ == '__main__':
    unittest.main()
