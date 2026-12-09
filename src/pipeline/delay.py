"""표시 지연 버퍼 — 영상을 D초 늦게 내보내 테두리·자막을 발화 시점에 맞춘다 (2026-11-09, 2차 멘토링 피드백).

ASD 이벤트는 발화보다 0.3~0.5초, CLOVA 자막은 문장 끝보다 0.7~1.5초 늦게 도착한다 (docs/experiments.md §12).
영상을 D초 늦게 그리면 그 사이 도착한 결과를 "그 프레임 시각의 상태"로 그릴 수 있어, 영상 기준 표시 지연이 0에 가까워진다.
대가는 화면 전체가 실제보다 D초 늦다는 것. 두 노트북 중계처럼 화면만 보는 자리에 쓰고,
한 방에서 노트북 한 대를 같이 볼 때는 쓰지 않는다(눈앞 사람과 어긋난다). 기본값 0 = 끔.

파이프라인 시계(core.Pipeline)는 역행할 수 없으므로 지연 시계 T = now − D 로 step 을 부르고,
이벤트는 t_end <= T 가 된 뒤에야 넘긴다. 자막도 같은 규칙이라 지연 영상이 그 문장 끝에 닿을 때 뜬다
(Pipeline.push_caption 이 t_end <= 도착 시각을 요구한다). 평가용 파일 모드에는 적용하지 않는다.

판정 앞당김 Δ (lookahead_s, 2026-12-01, experiments.md §17): 화자 점수는 최근 0.5초 평균이라 발화 시작·끝보다
0.25초씩 늦고, 소등은 히스테리시스까지 0.75초가 더 걸린다(§17-2). 지연 D 의 일부를 여기에 쓰면 그 꼬리를 되돌릴 수 있다 —
화면은 T 프레임을 그리되 **화자 이벤트는 T + Δ 까지** 넘기고 Pipeline 은 T + Δ 로 step 한다(`judge_clock`).
자막은 Δ 없이 T 기준 그대로(11/10 모임: 자막이 입보다 먼저 뜨면 어색). Δ ≤ D 여야 하고, 0 이면 11/9 동작과 같다.
"""
from collections import deque
import math


class DisplayDelay:
    def __init__(self, delay_s, max_backlog=2, lookahead_s=0):
        if isinstance(delay_s, bool) or not isinstance(delay_s, (int, float)) or not math.isfinite(delay_s) or delay_s <= 0:
            raise ValueError('표시 지연은 0보다 큰 유한한 초여야 합니다.')
        if (isinstance(lookahead_s, bool) or not isinstance(lookahead_s, (int, float))
                or not math.isfinite(lookahead_s) or not 0 <= lookahead_s <= delay_s):
            raise ValueError('판정 앞당김(lookahead_s)은 0 이상, 표시 지연 이하의 초여야 합니다.')
        self.delay_s = float(delay_s)
        self.lookahead_s = float(lookahead_s)   # 화자 이벤트만 이만큼 앞선 시계로 풀어 준다 (Δ)
        self.max_backlog = int(max_backlog)   # 지연 시계에 닿은 프레임이 이보다 많이 밀리면 옛것을 버린다
        self._frames = deque()      # (timestamp, frame, faces) 캡처 순
        self._speakers = []         # 아직 지연 시계에 닿지 않은 SpeakerEvent
        self._captions = []         # 아직 지연 시계에 닿지 않은 CaptionEvent
        self.dropped_frames = 0     # 한 번에 둘 이상 풀려 버린 옛 프레임 수

    def clock(self, now):
        """실제 세션 시각 → 지연 시계 T (화면에 나가는 프레임의 시각). 0 미만이면 아직 버퍼를 채우는 중이다."""
        return now - self.delay_s

    def judge_clock(self, t):
        """지연 시계 t → 파이프라인(안정화기)에 넘길 시각 T + Δ. 이 시각으로 Pipeline.step 을 부른다."""
        return t + self.lookahead_s

    def push_frame(self, timestamp, frame, faces=()):
        self._frames.append((timestamp, frame, list(faces)))

    def hold(self, speakers=(), captions=()):
        self._speakers.extend(speakers)
        self._captions.extend(captions)

    def release(self, t):
        """지연 시계 t 까지의 것을 돌려준다: (프레임|None, 그 프레임의 얼굴, 화자 이벤트, 자막).

        프레임은 t 이하 중 가장 오래된 하나. 호출 간격 흔들림으로 한 번에 둘이 닿아도 다음 호출에 내보내
        표시 fps 를 유지하고, 닿은 프레임이 max_backlog 보다 많이 쌓였을 때만 옛것을 버린다.
        화자 이벤트는 t_end <= t + Δ(lookahead_s), 자막은 t_end <= t 인 것을 t_end 순으로.
        """
        frame, faces = None, []
        eligible = 0
        for ts, _, _ in self._frames:
            if ts > t:
                break
            eligible += 1
        while eligible > self.max_backlog + 1:
            self._frames.popleft()
            self.dropped_frames += 1
            eligible -= 1
        if eligible:
            _, frame, faces = self._frames.popleft()
        speakers, self._speakers = self._split_due(self._speakers, self.judge_clock(t))
        captions, self._captions = self._split_due(self._captions, t)
        return frame, faces, speakers, captions

    @staticmethod
    def _split_due(events, t):
        due = sorted((e for e in events if e['t_end'] <= t), key=lambda e: (e['t_end'], e['t_start']))
        return due, [e for e in events if e['t_end'] > t]

    @property
    def buffered_frames(self):
        return len(self._frames)

    @property
    def pending_events(self):
        return len(self._speakers) + len(self._captions)
