"""중계 서버 방·PIN·쿠키 인증 — 실제 HTTP(루프백, https 끔)로 입장 흐름을 검증한다. 루프백 신뢰는 꺼서 외부 기기처럼 본다."""
import http.client
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from relay import RelayServer, validate_relay_config


def free_port():
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
        s.bind(('::1', 0))
        return s.getsockname()[1]


class RelayRoomTest(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.tmp = tempfile.TemporaryDirectory()
        settings = validate_relay_config({'relay': {'https': False, 'port': self.port}})
        self.relay = RelayServer(settings, Path(self.tmp.name) / 'typed.jsonl')
        self.relay.trust_loopback = False          # 테스트 요청을 외부 기기로 취급
        self.relay.start()

    def tearDown(self):
        self.relay.stop()
        self.tmp.cleanup()

    def request(self, method, path, body=None, cookie=None, extra=None):
        conn = http.client.HTTPConnection('::1', self.port, timeout=5)
        headers = dict(extra or {})
        if body is not None:
            body = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if cookie:
            headers['Cookie'] = cookie
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_leave_clears_cookie_and_redirects(self):
        self.relay.create_room('t', '1234')
        resp, _ = self.request('POST', '/join', {'pin': '1234'})
        cookie = resp.getheader('Set-Cookie').split(';')[0]
        self.assertEqual(self.request('GET', '/', cookie=cookie)[0].status, 200)
        resp, data = self.request('POST', '/leave', cookie=cookie)
        self.assertEqual((resp.status, json.loads(data)), (200, {'ok': True}))
        self.assertIn('Max-Age=0', resp.getheader('Set-Cookie'))
        self.assertTrue(resp.getheader('Set-Cookie').startswith('glitter_room=;'))
        resp, _ = self.request('GET', '/leave')
        self.assertEqual((resp.status, resp.getheader('Location')), (302, '/join'))
        self.assertIn('Max-Age=0', resp.getheader('Set-Cookie'))

    def test_lobby_denies_everything_but_join_and_room(self):
        resp, _ = self.request('GET', '/')
        self.assertEqual(resp.status, 302)
        self.assertTrue(resp.getheader('Location').startswith('/join'))
        resp, _ = self.request('GET', '/messages?since=0')
        self.assertEqual(resp.status, 401)
        resp, _ = self.request('POST', '/say', {'text': '안녕'})
        self.assertEqual(resp.status, 401)
        resp, data = self.request('GET', '/room')
        self.assertEqual((resp.status, json.loads(data)['state']), (200, 'lobby'))
        resp, _ = self.request('GET', '/join')
        self.assertEqual(resp.status, 200)
        resp, data = self.request('POST', '/join', {'pin': '1234'})
        self.assertEqual(resp.status, 409)                # 방이 아직 없음

    def test_host_endpoints_require_local(self):
        resp, _ = self.request('GET', '/host')
        self.assertEqual(resp.status, 403)
        resp, _ = self.request('POST', '/host/start', {'name': 'x', 'pin': '1234'})
        self.assertEqual(resp.status, 403)
        self.relay.trust_loopback = True
        resp, data = self.request('GET', '/host/status')
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data)['state'], 'lobby')
        self.assertRegex(json.loads(data)['suggested_pin'], r'^\d{4}$')
        resp, data = self.request('POST', '/host/start', {'name': '  7조 토론  ', 'pin': '2468'})
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data)['name'], '7조 토론')
        self.assertTrue(self.relay.start_requested.is_set())
        resp, data = self.request('GET', '/host/qr.svg')
        self.assertEqual((resp.status, resp.getheader('Content-Type')), (200, 'image/svg+xml'))
        self.assertIn(b'<svg', data)

    def test_tunneled_requests_are_not_host(self):
        """--tunnel: cloudflared 를 지나온 요청은 127.0.0.1 에서 오지만 Cloudflare 헤더가 있으면 호스트가 아니다."""
        self.relay.trust_loopback = True
        for header in ('Cf-Connecting-Ip', 'X-Forwarded-For'):
            resp, _ = self.request('GET', '/host', extra={header: '203.0.113.5'})
            self.assertEqual(resp.status, 403, header)
            resp, _ = self.request('POST', '/host/start', {'name': 'x', 'pin': '1234'}, extra={header: '203.0.113.5'})
            self.assertEqual(resp.status, 403, header)
        self.assertFalse(self.relay.start_requested.is_set())
        # 헤더 없는 진짜 루프백은 여전히 호스트
        resp, _ = self.request('GET', '/host/status')
        self.assertEqual(resp.status, 200)
        # 터널로 온 참가자는 PIN 으로 입장한다 (방이 열린 뒤)
        self.relay.create_room('t', '1357', 'remote')
        resp, _ = self.request('POST', '/join', {'pin': '1357'}, extra={'Cf-Connecting-Ip': '203.0.113.5'})
        self.assertEqual(resp.status, 200)
        self.assertIn('glitter_room=', resp.getheader('Set-Cookie') or '')

    def test_public_url_leads_join_and_status(self):
        self.relay.trust_loopback = True
        self.relay.create_room('t', '1357', 'remote')
        self.assertTrue(self.relay.join_url().startswith('http://'))
        self.relay.public_url = 'https://abc-def.trycloudflare.com'
        self.assertEqual(self.relay.join_url(), 'https://abc-def.trycloudflare.com/join')
        self.assertEqual(self.relay.urls()[0], ('https://abc-def.trycloudflare.com/', 'https://abc-def.trycloudflare.com/hearing'))
        resp, data = self.request('GET', '/host/status')
        st = json.loads(data)
        self.assertEqual(st['urls'][0], 'https://abc-def.trycloudflare.com/join')
        self.assertEqual((st['public_url'], st['tunnel_alive']), ('https://abc-def.trycloudflare.com', None))
        resp, data = self.request('GET', '/host/qr.svg')
        self.assertEqual(resp.status, 200)

    def test_join_flow_sets_cookie_and_opens_room(self):
        self.relay.create_room('방', '0420')
        resp, data = self.request('POST', '/join', {'pin': '9999'})
        self.assertEqual(resp.status, 403)
        resp, data = self.request('POST', '/join', {'pin': '0420'})
        self.assertEqual(resp.status, 200)
        cookie = resp.getheader('Set-Cookie')
        self.assertIn('glitter_room=', cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertNotIn('Secure', cookie)                 # https 끈 테스트 서버
        token = cookie.split(';')[0]
        for path in ('/', '/hearing'):
            resp, _ = self.request('GET', path, cookie=token)
            self.assertEqual(resp.status, 200, path)
        resp, data = self.request('POST', '/say', {'text': '들어왔어요'}, cookie=token)
        self.assertEqual(resp.status, 200)
        resp, data = self.request('GET', '/messages?since=0', cookie=token)
        self.assertEqual(json.loads(data)['messages'][0]['text'], '들어왔어요')
        resp, _ = self.request('GET', '/', cookie='glitter_room=wrong')
        self.assertEqual(resp.status, 302)
        resp, _ = self.request('GET', '/join?next=/hearing', cookie=token)
        self.assertEqual((resp.status, resp.getheader('Location')), (302, '/hearing'))

    def test_pin_validation_and_end(self):
        for bad in ('12', 'abcd', '123456789', None, 1234):
            with self.assertRaises(ValueError):
                self.relay.create_room('x', bad)
        self.relay.create_room('x', '1234')
        self.relay.create_room('y', '5678')                # live 면 그대로 둔다
        self.assertEqual(self.relay.room_name, 'x')
        self.assertTrue(self.relay.check_pin('1234'))
        self.relay.trust_loopback = True
        resp, data = self.request('POST', '/host/end', {})
        self.assertEqual(json.loads(data)['state'], 'ended')
        self.assertTrue(self.relay.end_requested.is_set())
        resp, _ = self.request('POST', '/join', {'pin': '1234'})
        self.assertEqual(resp.status, 409)
        with self.assertRaises(ValueError):
            self.relay.create_room('z', '1234')


if __name__ == '__main__':
    unittest.main()
