#!/usr/bin/env python3
"""가짜 데이터로 파이프라인 연결 확인. 마이크·카메라·API 호출 없음."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline import Pipeline


def speaker(track, start, end):
    return {'t_start': start, 't_end': end, 'track_id': track,
            'score': 0.9, 'bbox': (100 + track * 200, 80, 120, 150)}


def main():
    pipeline = Pipeline()
    # 연속 판정으로 실제 점등되어 배정된 색만 동시 발화 표시에 쓴다.
    for index in range(3):
        pipeline.step((index + 1) * .04, speakers=[
            speaker(track, index * .04, (index + 1) * .04) for track in (0, 1)])
    pipeline.push_speaker(speaker(0, 0, 2))
    pipeline.push_speaker(speaker(1, 2, 4))
    # 3초에 도착했지만 0~2초에 말한 첫 사람에게 연결한다.
    pipeline.push_caption({'t_start': 0, 't_end': 2, 'text': '첫 번째 사람의 발언입니다.'}, received_at=3)
    print('늦게 도착한 자막:', json.dumps(pipeline.snapshot(3), ensure_ascii=False))
    pipeline.push_speaker(speaker(0, 4, 6))
    pipeline.push_speaker(speaker(1, 5, 6))
    pipeline.push_caption({'t_start': 4, 't_end': 6, 'text': '동시에 말한 구간입니다.'}, received_at=7)
    print('동시 발화는 무색:', json.dumps(pipeline.snapshot(7), ensure_ascii=False))
    print('표시 기한 경과:', json.dumps(pipeline.snapshot(13), ensure_ascii=False))

    stable = Pipeline()
    def feed(index, score):
        event = speaker(0, index * .04, (index + 1) * .04)
        event['score'] = score
        stable.push_speaker(event)
    feed(0, .9)
    print('1프레임: 아직 소등:', json.dumps(stable.snapshot(.04), ensure_ascii=False))
    for index in (1, 2):
        feed(index, .9)
    print('3프레임 연속: 점등:', json.dumps(stable.snapshot(.12), ensure_ascii=False))
    feed(3, stable._display.settings['off_threshold'] - .1)
    print('잠깐 낮은 점수: 유지:', json.dumps(stable.snapshot(.16), ensure_ascii=False))
    for index in range(4, 8):
        feed(index, stable._display.settings['off_threshold'] - .1)
    print('5프레임 연속 낮음: 소등:', json.dumps(stable.snapshot(.32), ensure_ascii=False))
    for index in range(8, 11):
        feed(index, .9)
    print('다시 발언: 점등:', json.dumps(stable.snapshot(.44), ensure_ascii=False))
    print('새 판정 없음: 만료:', json.dumps(stable.snapshot(1.3), ensure_ascii=False))


if __name__ == '__main__':
    main()
