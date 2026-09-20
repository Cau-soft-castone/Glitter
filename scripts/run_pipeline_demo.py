#!/usr/bin/env python3
"""가짜 데이터로 파이프라인 연결 확인. 마이크·카메라·API 호출 없음."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pipeline import Pipeline


def speaker(track, start, end):
    return {'t_start': start, 't_end': end, 'track_id': track,
            'score': 0.9, 'bbox': (100, 80, 120, 150)}


def main():
    pipeline = Pipeline()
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


if __name__ == '__main__':
    main()
