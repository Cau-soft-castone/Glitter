"""판정 입력을 참가자 기기에서 받기 — RemoteInput 슬롯·큐, RemoteAudioFeeder 샘플 시계, HTTP 경로(/input/*)."""
import http.client
import json
import queue
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from relay import RelayServer, validate_relay_config  # noqa: E402
from relay.remote_input import RemoteAudioFeeder, RemoteInput  # noqa: E402

JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 20


class FakeFanout:
    def __init__(self):
        self.samples = 0
        self.chunks = []

    def feed(self, pcm):
        self.chunks.append(pcm)
        self.samples += len(pcm) // 2


class RemoteInputTest(unittest.TestCase):
    def test_video_keeps_latest_and_skips_backlog(self):
        ri = RemoteInput()
        self.assertEqual(ri.next_video(0, timeout=0.01), (0, None, None))
        ri.put_video(JPEG + b'1')
        ri.put_video(JPEG + b'2')
        seq, jpeg, arrival = ri.next_video(0, timeout=0.01)
        self.assertEqual((seq, jpeg[-1:]), (2, b'2'))
        self.assertIsInstance(arrival, float)
        self.assertEqual(ri.next_video(seq, timeout=0.01), (2, None, None))

    def test_video_stale_by_capture_time(self):
        """동시 전송(--tunnel)으로 먼저 찍은 장이 늦게 오면 버린다. 촬영 시각이 없으면 예전처럼 도착 순."""
        ri = RemoteInput()
        self.assertEqual(ri.put_video(JPEG + b'a', captured=10.00), 1)
        self.assertEqual(ri.put_video(JPEG + b'c', captured=10.08), 2)
        self.assertEqual(ri.put_video(JPEG + b'b', captured=10.04), 2)      # 늦게 온 옛 프레임: seq 안 오름
        self.assertEqual(ri.video_stale, 1)
        seq, jpeg, _ = ri.next_video(0, timeout=0.1)
        self.assertEqual((seq, jpeg), (2, JPEG + b'c'))
        self.assertEqual(ri.put_video(JPEG + b'd'), 3)                        # 촬영 시각 없는 요청은 그대로 받는다
        self.assertEqual(ri.stats()['video_stale'], 1)

    def test_video_capture_clock_reset_after_rejoin(self):
        """/hearing 나가기 → 재입장(새 페이지)이면 performance.now() 가 0 근처로 돌아온다. 버리지 않고 새 시계로 받는다."""
        from relay.remote_input import RemoteInput
        ri = RemoteInput()
        self.assertEqual(ri.put_video(JPEG + b'a', captured=120.00), 1)
        self.assertEqual(ri.put_video(JPEG + b'b', captured=120.04), 2)
        self.assertEqual(ri.put_video(JPEG + b'c', captured=0.50), 3)       # 재입장 첫 프레임: 받아들인다
        self.assertEqual(ri.put_video(JPEG + b'd', captured=0.54), 4)
        self.assertEqual(ri.put_video(JPEG + b'e', captured=0.52), 4)       # 새 시계 안의 순서 역전은 여전히 버린다
        self.assertEqual(ri.video_resets, 1)
        self.assertEqual(ri.video_stale, 1)
        self.assertEqual(ri.stats()['video_resets'], 1)

    def test_audio_queue_is_fifo_and_bounded(self):
        ri = RemoteInput(audio_queue_s=0.3, audio_chunk_s=0.1)      # 3청크
        for i in range(5):
            ri.put_audio(i * 1600, bytes([i]) * 3200)
        self.assertEqual(ri.audio_dropped, 2)
        got = [ri.next_audio(timeout=0.01)[0] for _ in range(3)]
        self.assertEqual(got, [2 * 1600, 3 * 1600, 4 * 1600])
        self.assertIsNone(ri.next_audio(timeout=0.01))
        self.assertEqual(ri.stats()['audio_received'], 5)


class RemoteAudioFeederTest(unittest.TestCase):
    def setUp(self):
        self.fanout = FakeFanout()
        self.origin = 1000.0
        self.feeder = RemoteAudioFeeder(self.fanout, self.origin, chunk_samples=480, fill_speed=1e9)

    def chunk(self, n=1600, value=1):
        return value.to_bytes(2, 'little', signed=True) * n

    def test_rechunks_to_480_samples_and_keeps_remainder(self):
        self.feeder.feed(0, self.chunk(1600), self.origin + 0.1)
        self.assertEqual([len(c) for c in self.fanout.chunks], [960, 960, 960])   # 1440 샘플 보냄, 160 샘플 대기
        self.assertAlmostEqual(self.feeder.clock, 0.1, places=6)                # 대기분 포함
        self.feeder.feed(1600, self.chunk(1600), self.origin + 0.2)
        self.assertEqual(len(self.fanout.chunks), 6)
        self.assertEqual(self.feeder.filled_s, 0.0)

    def test_gap_in_sample_index_is_filled_with_silence(self):
        self.feeder.feed(0, self.chunk(1600), self.origin + 0.1)
        self.feeder.feed(4800, self.chunk(1600), self.origin + 0.4)             # 3200 샘플(0.2초) 유실
        self.assertEqual(self.feeder.gaps, 1)
        self.assertAlmostEqual(self.feeder.filled_s, 0.2, places=6)
        self.assertAlmostEqual(self.feeder.clock, 0.4, places=6)
        silence = b''.join(self.fanout.chunks)[3200:3200 + 6400]
        self.assertEqual(silence, bytes(6400))

    def test_late_burst_with_continuous_index_is_not_filled(self):
        self.feeder.feed(0, self.chunk(1600), self.origin + 0.1)
        for k in range(1, 11):                                                 # 1초치가 2초 뒤에 몰려옴
            self.feeder.feed(k * 1600, self.chunk(1600), self.origin + 2.1)
        self.assertEqual((self.feeder.gaps, self.feeder.resets, self.feeder.filled_s), (0, 0, 0.0))
        self.assertAlmostEqual(self.feeder.clock, 1.1, places=6)

    def test_reset_fills_elapsed_time_only_when_large(self):
        self.feeder.feed(0, self.chunk(1600), self.origin + 0.1)
        self.feeder.feed(0, self.chunk(1600), self.origin + 0.25)               # 번호 되돌아감, 0.15초 뒤 → 채우지 않음
        self.assertEqual((self.feeder.resets, self.feeder.filled_s), (1, 0.0))
        self.feeder.feed(1600, self.chunk(1600), self.origin + 0.35)
        self.feeder.feed(0, self.chunk(1600), self.origin + 3.4)                # 새로고침 뒤 3초 → 그만큼 채움
        self.assertEqual(self.feeder.resets, 2)
        self.assertAlmostEqual(self.feeder.filled_s, 3.0, delta=0.01)
        self.assertAlmostEqual(self.feeder.clock, 3.4, delta=0.01)

    def test_waits_for_inbox_room(self):
        inbox = queue.Queue(maxsize=12)
        feeder = RemoteAudioFeeder(self.fanout, self.origin, chunk_samples=480, inbox=inbox, fill_speed=1e9)
        for _ in range(4):
            inbox.put(('audio', 0, b''))
        t = time.perf_counter()
        import threading
        threading.Timer(0.05, lambda: [inbox.get() for _ in range(4)]).start()
        feeder.feed(0, self.chunk(480), self.origin + 0.03)
        self.assertGreaterEqual(time.perf_counter() - t, 0.04)                 # 큐가 비워질 때까지 기다렸다


def free_port():
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
        s.bind(('::1', 0))
        return s.getsockname()[1]


class RemoteInputHttpTest(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.tmp = tempfile.TemporaryDirectory()
        settings = validate_relay_config({'relay': {'https': False, 'port': self.port}})
        self.relay = RelayServer(settings, Path(self.tmp.name) / 'typed.jsonl')
        self.relay.trust_loopback = False
        self.relay.start()

    def tearDown(self):
        self.relay.stop()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None, cookie=None):
        conn = http.client.HTTPConnection('::1', self.port, timeout=5)
        hdr = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode('utf-8')
            hdr['Content-Type'] = 'application/json'
        if cookie:
            hdr['Cookie'] = cookie
        conn.request(method, path, body=body, headers=hdr)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def join(self):
        self.relay.create_room('t', '1234', 'remote')
        resp, _ = self.request('POST', '/join', {'pin': '1234'})
        self.assertEqual(resp.status, 200)
        return resp.getheader('Set-Cookie').split(';')[0]

    def test_input_mode_in_status_and_pages(self):
        self.assertEqual(json.loads(self.request('GET', '/room')[1])['input'], 'mac')
        cookie = self.join()
        self.assertEqual(json.loads(self.request('GET', '/room')[1])['input'], 'remote')
        resp, html = self.request('GET', '/hearing', cookie=cookie)
        self.assertIn(b"mode: 'remote'", html)
        self.assertNotIn(b'__INPUT_', html)
        resp, js = self.request('GET', '/input/worklet.js', cookie=cookie)
        self.assertEqual((resp.status, resp.getheader('Content-Type')), (200, 'text/javascript; charset=utf-8'))
        self.assertIn(b"registerProcessor('glitter-pcm'", js)

    def test_invalid_input_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.relay.create_room('t', '1234', 'phone')
        self.assertEqual(self.relay.room_state, 'lobby')

    def test_upload_requires_cookie_and_fills_slots(self):
        resp, _ = self.request('POST', '/input/video', JPEG, {'Content-Type': 'image/jpeg'})
        self.assertEqual(resp.status, 401)
        cookie = self.join()
        resp, data = self.request('POST', '/input/video', JPEG, {'Content-Type': 'image/jpeg'}, cookie)
        self.assertEqual((resp.status, json.loads(data)['seq']), (200, 1))
        resp, _ = self.request('POST', '/input/video', b'notjpeg', {'Content-Type': 'image/jpeg'}, cookie)
        self.assertEqual(resp.status, 400)
        resp, _ = self.request('POST', '/input/audio', bytes(3200), {'Content-Type': 'application/octet-stream'}, cookie)
        self.assertEqual(resp.status, 400)                                     # X-Glitter-Seq 없음
        resp, _ = self.request('POST', '/input/audio', bytes(3200), {'Content-Type': 'application/octet-stream', 'X-Glitter-Seq': '1600'}, cookie)
        self.assertEqual(resp.status, 200)
        item = self.relay.input.next_audio(timeout=0.1)
        self.assertEqual((item[0], len(item[1])), (1600, 3200))
        seq, jpeg, _ = self.relay.input.next_video(0, timeout=0.1)
        self.assertEqual((seq, jpeg), (1, JPEG))
        st = json.loads(self.request('GET', '/room')[1])
        self.assertEqual(st['input'], 'remote')


if __name__ == '__main__':
    unittest.main()
