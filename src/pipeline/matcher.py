"""가장 많이 겹치는 화자 선택. 외부 API 형식을 알지 못하는 순수 함수."""
from .events import CaptionEvent, SpeakerEvent


def match_speaker(caption: CaptionEvent, speakers: list[SpeakerEvent], *,
                  score_threshold: float, min_coverage: float) -> int | None:
    start, end = caption['t_start'], caption['t_end']
    if end <= start:
        return None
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
    tracks = list(merged)
    for index, track in enumerate(tracks):
        for other in tracks[index + 1:]:
            if any(min(b, d) > max(a, c) for a, b in merged[track] for c, d in merged[other]):
                return None  # 실제로 동시에 발화한 구간이 있음
    totals = sorted(((sum(b-a for a, b in spans), track)
                     for track, spans in merged.items()), reverse=True)
    # 단독 화자는 ASD가 간헐적으로 누락돼 전체 자막 구간의 커버리지가 낮아도
    # 다른 화자와 충돌할 가능성이 없으므로 확인된 화자 색을 유지한다.
    if len(totals) == 1:
        return totals[0][1]
    if not totals or totals[0][0] / (end-start) < min_coverage:
        return None
    if len(totals) > 1 and abs(totals[0][0] - totals[1][0]) < 1e-9:
        return None
    return totals[0][1]
