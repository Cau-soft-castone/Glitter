"""자막에 화자를 붙인다. 외부 API 형식을 알지 못하는 순수 함수.

규칙 (2026-11-03, 10/27 3인 라이브 두 테이크 시뮬레이션으로 결정. docs/experiments.md §8-6)
  1. 임계 이상 이벤트로 트랙별 발화 구간을 만든다.
  2. 두 트랙의 구간이 합쳐서 overlap_min_s 이상 겹치면 진짜 동시 발화 → None (자막 무색, 제안서 7.2).
     그보다 짧은 겹침은 화자 교대 때 앞 사람 점수가 늦게 떨어져 생기는 것이라 무시한다.
  3. 후보가 하나면 그 트랙. ASD 가 간헐적으로 빠져도 다른 화자와 충돌하지 않으므로 색을 유지한다.
  4. 후보가 여럿이면 **자막 끝에 가장 가까운 트랙**. STT 자막은 발화가 끝나는 지점에서 잘리고 ASD 는
     0.3~0.6초 늦게 켜지므로, 자막 안에서 가장 늦게까지 말한 사람이 그 자막의 화자다.
     커버리지 최대 규칙은 앞 사람의 소등 꼬리가 짧은 자막의 대부분을 덮어 틀린 색을 냈다.
     - 그 트랙의 자막 안 발화가 tail_min_s 미만이면 근거 부족 → None
     - 두 트랙이 자막 끝에서 tail_gap_s 안에 같이 끝나면 구분 불가 → None
"""
from .events import CaptionEvent, SpeakerEvent


def _merged_spans(caption, speakers, score_threshold):
    start, end = caption['t_start'], caption['t_end']
    spans = {}
    for event in speakers:
        if event['score'] < score_threshold:
            continue
        left, right = max(start, event['t_start']), min(end, event['t_end'])
        if right > left:
            spans.setdefault(event['track_id'], []).append((left, right))
    # 같은 화자의 겹치는 프레임/구간을 합쳐 중복 가산하지 않는다.
    merged = {}
    for track, intervals in spans.items():
        result = []
        for left, right in sorted(intervals):
            if result and left <= result[-1][1]:
                result[-1] = (result[-1][0], max(right, result[-1][1]))
            else:
                result.append((left, right))
        merged[track] = result
    return merged


def overlapping_tracks(caption: CaptionEvent, speakers: list[SpeakerEvent], *,
                       score_threshold: float, overlap_min_s: float) -> list[int]:
    """자막 안에서 기준 시간 이상 겹친 트랙 쌍의 ID를 반환한다."""
    merged = _merged_spans(caption, speakers, score_threshold)
    tracks = list(merged)
    overlapping = set()
    for index, track in enumerate(tracks):
        for other in tracks[index + 1:]:
            overlap = sum(max(0.0, min(b, d) - max(a, c))
                          for a, b in merged[track] for c, d in merged[other])
            if overlap >= overlap_min_s:
                overlapping.update((track, other))
    return sorted(overlapping)


def match_speaker(caption: CaptionEvent, speakers: list[SpeakerEvent], *,
                  score_threshold: float, overlap_min_s: float,
                  tail_min_s: float, tail_gap_s: float) -> int | None:
    if caption['t_end'] <= caption['t_start']:
        return None
    merged = _merged_spans(caption, speakers, score_threshold)
    if not merged:
        return None
    tracks = list(merged)
    if overlapping_tracks(caption, speakers, score_threshold=score_threshold,
                          overlap_min_s=overlap_min_s):
        return None
    if len(tracks) == 1:
        return tracks[0]
    ranked = sorted(((max(right for _, right in spans), sum(b - a for a, b in spans), track)
                     for track, spans in merged.items()), reverse=True)
    (last, covered, track), (second_last, _, _) = ranked[0], ranked[1]
    if covered < tail_min_s:
        return None
    if last - second_last < tail_gap_s:
        return None
    return track
