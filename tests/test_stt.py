"""비용 없이 응답 변환과 스트림 종료/오류 처리를 검증한다."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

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

    @patch.dict(os.environ, {'CLOVA_STREAM_SECRET_KEY': ''})
    def test_missing_key_fails_before_network(self):
        with self.assertRaises(STTError):
            ClovaSTT()


if __name__ == '__main__':
    unittest.main()
