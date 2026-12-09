"""비용 없이 응답 변환과 스트림 종료/오류 처리를 검증한다."""
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import grpc
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from stt.client import ClovaSTT, STTError, parse_caption
from stt import nest_pb2 as pb


def response(value):
    return pb.NestResponse(contents=json.dumps(value))


class FakeCall:
    def __init__(self, requests):
        self.requests = requests
        self.cancelled = False

    def __iter__(self):
        first = next(self.requests)
        assert first.type == pb.CONFIG
        yield response({'config': {'status': 'Success'}})
        for req in self.requests:
            if json.loads(req.data.extra_contents)['epFlag']:
                yield response({'transcription': {'text': '마지막 자막', 'startTimestamp': 10,
                                'endTimestamp': 500, 'epFlag': True}})
                return

    def cancel(self):
        self.cancelled = True


class FakeChannel:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        pass

    def stream_stream(self, *args, **kwargs):
        return lambda requests, **kw: FakeCall(requests)


class RotatingCall(FakeCall):
    count = 0

    def __iter__(self):
        session = RotatingCall.count
        RotatingCall.count += 1
        first = next(self.requests)
        assert first.type == pb.CONFIG
        yield response({'config': {'status': 'Success'}})
        for req in self.requests:
            if json.loads(req.data.extra_contents)['epFlag']:
                yield response({'transcription': {
                    'text': f'{session + 1}번 연결', 'startTimestamp': 10,
                    'endTimestamp': 50, 'epFlag': True}})
                return


class RetryingChannel(FakeChannel):
    def __init__(self):
        self.calls = 0

    def stream_stream(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            def close_before_audio(requests, **kw):
                next(requests)
                return iter([response({'config': {'status': 'Success'}})])
            return close_before_audio
        return lambda requests, **kw: FakeCall(requests)


class Tests(unittest.TestCase):
    def test_timestamp_offset_and_segment_text(self):
        payload = {'transcription': {'text': ' 둘째 문장 ', 'position': 8,
                   'startTimestamp': 2100, 'endTimestamp': 3500}}
        self.assertEqual(parse_caption(payload, 100),
                         {'t_start': 102.1, 't_end': 103.5, 'text': '둘째 문장'})

    def test_errors_are_not_silent(self):
        for payload in ({'config': {'status': 'Not Authorized'}},
                        {'recognize': {'audio': {'status': 'Invalid format'}}},
                        {'transcription': {'text': '말', 'startTimestamp': 50, 'endTimestamp': 10}},
                        {'transcription': {'text': '말'}}):
            with self.subTest(payload=payload), self.assertRaises(STTError):
                parse_caption(payload)

    def test_empty_ack(self):
        self.assertIsNone(parse_caption({'transcription': {'text': '', 'epFlag': True}}))

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    @patch('stt.client.grpc.secure_channel', return_value=FakeChannel())
    def test_flush_delivers_last_caption_and_thread_exits(self, unused):
        client = ClovaSTT().start()
        try:
            client.feed(bytes(3200))
            with self.assertRaises(ValueError):
                client.feed(b'x')
            events = client.finish()
            self.assertEqual(events[0]['text'], '마지막 자막')
            self.assertFalse(client._thread.is_alive())
            with self.assertRaises(STTError):
                client.feed(bytes(2))
        finally:
            client.abort()

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    def test_rotates_connection_and_keeps_timestamp_continuous(self):
        RotatingCall.count = 0
        class RotatingChannel(FakeChannel):
            def stream_stream(self, *args, **kwargs):
                return lambda requests, **kw: RotatingCall(requests)
        with patch('stt.client.grpc.secure_channel', return_value=RotatingChannel()):
            client = ClovaSTT()
            client.settings['reconnect_seconds'] = 0.15
            client.start()
            try:
                client.feed(bytes(3200))
                client.feed(bytes(3200))
                client.feed(bytes(3200))
                events = client.finish()
            finally:
                client.abort()
        self.assertEqual([event['text'] for event in events], ['1번 연결', '2번 연결'])
        self.assertAlmostEqual(events[0]['t_start'], 0.01)
        self.assertAlmostEqual(events[1]['t_start'], 0.21)
        self.assertEqual(RotatingCall.count, 2)

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    def test_retries_when_stream_closes_early(self):
        channel = RetryingChannel()
        with patch('stt.client.grpc.secure_channel', return_value=channel):
            client = ClovaSTT()
            client.settings['reconnect_delay'] = 0.001
            client.start()
            try:
                client.feed(bytes(3200))
                events = client.finish()
            finally:
                client.abort()
        self.assertEqual(channel.calls, 2)
        self.assertEqual(events[0]['text'], '마지막 자막')

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    def test_rotation_without_reply_is_cut_and_reconnected(self):
        """교체 epFlag 응답이 finish_timeout 안에 안 오면 그 연결을 끊고 다음 연결로 간다(재시도 횟수 소비 없음).
        12/4 데모: 응답 대기 중 큐가 차 STT 가 통째로 꺼졌던 경로."""
        class FakeRpcError(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.CANCELLED

        class HangingCall(FakeCall):
            def __iter__(self):
                first = next(self.requests)
                assert first.type == pb.CONFIG
                yield response({'config': {'status': 'Success'}})
                for req in self.requests:
                    if json.loads(req.data.extra_contents)['epFlag']:
                        # 응답 없이 다음 요청만 기다린다 → 생성기가 시한 뒤 cancel() 하고 끝낸다.
                        for _ in self.requests:
                            pass
                        assert self.cancelled
                        raise FakeRpcError()

        class Channel(FakeChannel):
            def __init__(self):
                self.calls = 0

            def stream_stream(self, *args, **kwargs):
                self.calls += 1
                factory = HangingCall if self.calls == 1 else FakeCall
                return lambda requests, **kw: factory(requests)

        channel = Channel()
        with patch('stt.client.grpc.secure_channel', return_value=channel):
            client = ClovaSTT()
            client.settings['reconnect_seconds'] = 0.05     # 첫 청크(0.1초)에서 바로 교체
            client.settings['finish_timeout'] = 0.3
            client.settings['reconnect_attempts'] = 0       # 장애로 셌다면 여기서 실패해야 한다
            client.start()
            try:
                client.feed(bytes(3200))
                # 시한(0.3초)이 지나 두 번째 연결로 넘어갈 때까지 기다린 뒤 끝낸다. 실제로는 그 사이 음성이 큐에 쌓인다.
                deadline = time.monotonic() + 3
                while channel.calls < 2 and time.monotonic() < deadline:
                    time.sleep(0.02)
                events = client.finish()
            finally:
                client.abort()
        self.assertEqual(channel.calls, 2)
        self.assertEqual(client.rotate_timeouts, 1)
        self.assertEqual(events[0]['text'], '마지막 자막')
        self.assertAlmostEqual(events[0]['t_start'], 0.1 + 0.01)    # 끊긴 연결이 보낸 0.1초가 기준점에 더해진다

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    @patch('stt.client.grpc.secure_channel', return_value=FakeChannel())
    def test_request_generator_exits_when_session_closed(self, unused):
        """세션이 응답 없이 끝나면(closed) 전송 생성기가 대기 루프에서 빠져나온다 — 스레드 누수 방지."""
        client = ClovaSTT()
        state = client._new_state()
        state['closed'].set()
        requests = list(client._requests(threading.Event(), state))
        self.assertEqual([req.type for req in requests], [pb.CONFIG])

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': 'test-only',
                             'CLOVA_GRPC_URL': 'clovaspeech-gw.ncloud.com:50051'})
    @patch('stt.client.grpc.secure_channel', return_value=FakeChannel())
    def test_rebase_after_start_moves_caption_times(self, unused):
        client = ClovaSTT().start()
        try:
            client.rebase(100.0)
            client.feed(bytes(3200))
            events = client.finish()
        finally:
            client.abort()
        self.assertAlmostEqual(events[0]['t_start'], 100.01)
        with self.assertRaises(STTError):
            client.rebase(float('nan'))

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': ''})
    def test_missing_key_fails_before_network(self):
        with self.assertRaises(STTError):
            ClovaSTT()


if __name__ == '__main__':
    unittest.main()
