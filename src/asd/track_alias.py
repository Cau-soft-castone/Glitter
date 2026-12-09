"""위치 기반 track_id 승계 (FR-03, 11/4).

InspireFace 는 고개를 돌리거나 가려졌다 나타나면 같은 사람에게 새 face id 를 주곤 한다 (10/9 옆모습 테스트에서
한 좌석에 id 3~7개). 착석형 토론은 자리 이동·퇴장이 범위 밖이므로 "방금 사라진 트랙의 자리에 나타난 새 트랙"
은 같은 사람으로 보고 옛 id 를 물려준다. 파이프라인은 처음부터 안정된 id 를 받으므로 색이 유지된다.

규칙
  - 새 raw id 가 처음 보일 때, 최근 gap_s 안에 보였고 지금 프레임에는 없는 안정 id 중 마지막 박스와의
    IoU 가 iou 이상인 것이 있으면 그중 최대 IoU 의 id 를 물려받는다.
  - 같은 프레임에 두 얼굴이 같은 안정 id 로 모이면(옛 id 가 다른 자리에 다시 나타남 등) 뒤에 승계한 쪽의
    승계를 풀어 자기 raw id 로 돌린다. 서로 다른 두 사람을 합치지 않는 안전장치.
  - 한 번 정한 매핑은 세션 동안 유지한다. DeepTalk 의 원본 id 는 바꾸지 않고 이벤트·last_faces 에만 적용한다.
"""


def iou(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    left, top = max(ax, bx), max(ay, by)
    right, bottom = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, right - left) * max(0.0, bottom - top)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


class TrackAliaser:
    def __init__(self, iou_threshold, gap_s):
        if not (0 < iou_threshold <= 1):
            raise ValueError('asd.reid_iou 는 0 초과 1 이하여야 합니다.')
        if gap_s < 0:
            raise ValueError('asd.reid_gap_s 는 0 이상이어야 합니다.')
        self.iou_threshold = float(iou_threshold)
        self.gap_s = float(gap_s)
        self.alias = {}        # raw id → 안정 id (자기 자신이면 없음)
        self.last = {}         # 안정 id → (bbox, 마지막으로 본 시각)
        self.known = set()     # 한 번이라도 본 raw id
        self.inherited = 0     # 승계 횟수 (로그·검증용)

    def stable(self, raw):
        return self.alias.get(raw, raw)

    def resolve(self, faces, now):
        """faces: [(raw_id, bbox)] 한 프레임. 반환: {raw_id: 안정 id}."""
        present_raw = [raw for raw, _ in faces]
        mapping = {raw: self.stable(raw) for raw in present_raw}
        taken = set(mapping[raw] for raw in present_raw if raw in self.known)
        for raw, box in faces:
            if raw in self.known:
                continue
            self.known.add(raw)
            best, best_iou = None, 0.0
            for sid, (last_box, seen) in self.last.items():
                if sid in taken or now - seen > self.gap_s:
                    continue
                score = iou(box, last_box)
                if score >= self.iou_threshold and score > best_iou:
                    best, best_iou = sid, score
            if best is not None:
                self.alias[raw] = best
                mapping[raw] = best
                taken.add(best)
                self.inherited += 1
            else:
                taken.add(raw)
        # 충돌: 같은 프레임에 같은 안정 id 가 둘이면 승계한 쪽을 풀어 자기 raw id 로
        by_stable = {}
        for raw in present_raw:
            by_stable.setdefault(mapping[raw], []).append(raw)
        for sid, raws in by_stable.items():
            if len(raws) < 2:
                continue
            for raw in raws:
                if raw != sid and raw in self.alias:
                    del self.alias[raw]
                    mapping[raw] = raw
        for raw, box in faces:
            self.last[mapping[raw]] = (tuple(box), now)
        return mapping
