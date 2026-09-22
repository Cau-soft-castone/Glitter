# 저장 포맷 (4주차 과제)

- 작성: 2026-09-20 상민. 근거: `scripts/run_asd.py`, `scripts/run_stt.py`, `scripts/eval/*`, `README.md`
- 상태: **확정 (2026-09-21).** §1 은 코드가 이미 정한 것, §2~3 은 PM(상민) 결정으로 권장안을 채택한 것이다. 결정 5·8 은 다른 담당자 코드에 걸려 **제안 상태**로 남긴다. 이의는 9/22 미팅에서.
- 짝 문서: `docs/eval_scripts.md`, `docs/labeling_rules.md`

## 1. 이미 코드가 정한 것

### A. 예측 CSV — `scripts/results/{tag}.csv` (run_asd.py 출력)

한 프레임의 얼굴 하나가 한 행. 얼굴이 없는 프레임은 행이 없다. 헤더 있음, 14열.

| 열 | 형 | 의미 |
|---|---|---|
| `timestamp` | float, 소수 3자리 | video 모드: 미디어 초 (`frame_idx / fps`). webcam 모드: epoch 초 |
| `frame_idx` | int | 프레임 번호. 실측 `test.csv` 는 1부터 시작 (첫 행 1, 0.040s @25fps) |
| `track_id` | int | InspireFace 추적 ID. **같은 사람이 새 ID 를 받을 수 있다** (불안정). 정답 키로 쓰지 않는다 |
| `bbox_x` `bbox_y` `bbox_w` `bbox_h` | int px | 얼굴 박스, 좌상단 기준, 입력 해상도 픽셀 |
| `is_speaking` | 0/1 | **테두리가 화면에 켜졌는가.** 판정 + 히스테리시스 유지 + min-face 필터를 모두 거친 값 |
| `confidence` | float 4자리 / 빈칸 | 마지막 판정 점수. 빈칸 = 아직 판정 없음 (mAP 계산 시 −5 취급) |
| `fps` | float | 그 시점 처리 fps |
| `speaking_level` | `primary` / `secondary` / 빈칸 | 켜진 트랙 중 최고점 = primary, 나머지 = secondary |
| `yaw` `pitch` `roll` | float, 도 | 머리 자세. 각도별 정확도 분석용 |

- 오경보율·표시 지연은 `is_speaking` 으로 잰다. `confidence` 로 재면 유지·필터 효과가 빠진다.
- mAP 는 `confidence` 로 잰다 (점수 순위가 필요).

### B. fps 통계 — `scripts/results/{tag}_fps.txt`

한 줄: `frames=1581 mean=112.1 min=27.9 max=240.2 p50=101.3 p05=61.4`
NFR-04 보고값은 `mean` 과 `p05` 둘 다.

### C. 세션 영상 — `scripts/results/{tag}.mp4`

오버레이 포함. webcam 모드는 25fps 고정 저장이라 재생 속도가 실제와 다를 수 있다. 눈으로 확인하는 용도이며 분석은 CSV 로.

### D. STT 자막 — run_stt.py 표준 출력

JSON 한 줄 = CaptionEvent 하나. 파일 저장 기능은 없다 → 결정 5 (은찬 확인 필요).
```json
{"t_start": 12.0, "t_end": 18.5, "text": "..."}
```
시간은 스트림 시작 기준 초에 `time_offset` 을 더한 값.

### E. 모듈 간 형식 — README "모듈 간 데이터 형식"

`SpeakerEvent` / `CaptionEvent` / `DisplayState`. README 가 원본이며 여기서는 복사하지 않는다. README 에 "초안, 3주차에 확정"으로 남아 있다. 필드를 바꾸면 커밋에 `BREAKING:`.

### F. AVA 형식 정답 CSV (외부, 평가 스크립트 입력)

헤더 없음, 8열: `video_id, ts(초), x1, y1, x2, y2, label, entity_id`. 박스는 0~1 정규화. label 은 `SPEAKING_AUDIBLE | NOT_SPEAKING | SPEAKING_NOT_AUDIBLE`.
자체 라벨(결정 1)을 **변환기가 이 형식으로 만든다.** 사람이 직접 쓰는 포맷이 아니다.

### G. 파일 위치와 gitignore

| 내용 | 위치 | git |
|---|---|---|
| 영상 | `data/` | 무시 |
| 실행 결과 | `scripts/results/` | 무시 |
| 모델 | `~/.cache/deeptalk_asd` | 레포 밖 |

## 2. 결정 사항 요약

| # | 항목 | 결정 | 상태 |
|---|---|---|---|
| 1 | 정답 라벨 파일 | 구간 단위 CSV 4열, `data/labels/` 커밋 | 확정. gitignore **적용됨** |
| 2 | 화자 식별자 | 좌석 기호 A~F | 확정 |
| 3 | 좌석 ↔ 화면 위치 | 영상별 `_seats.csv` | 확정 |
| 4 | 동시 발화 표기 | 화자별 행 분리, 겹침 허용 | 확정. 0.3s 는 `config.yaml eval.overlap_min_s` |
| 5 | STT 자막 저장 | `{tag}_captions.jsonl` | **은찬 확인 필요** (은찬 코드) |
| 6 | 평가 결과 파일 | `{tag}_eval.json` + `docs/eval/results.md` | 확정 |
| 7 | 평가 영상 파일명 | `{날짜}_{인원}p_{테이크}.mp4` | 확정 |
| 8 | DisplayState 색 기준 | 9/22 결정: **현행 유지** (track_id 기준). 좌석 기반은 3단계 재식별 때 재검토 | 보류 |

## 3. 상세

### 결정 1. 정답 라벨 파일

**결정** `data/labels/{영상이름}.csv`, 헤더 있음, 4열.
```csv
t_start,t_end,speaker,note
12.30,18.10,A,
18.00,19.50,B,
25.00,26.20,C,laugh
40.10,40.60,,offscreen
```
- `t_start` `t_end`: 영상 시작 기준 초, 소수 2자리로 저장 (실제 정밀도는 0.1s).
- `speaker`: 좌석 기호 A~F. 소리 낸 사람을 알 수 없으면 빈칸.
- `note`: 빈칸이면 **발화**. 값이 있으면 발화가 아닌 소리 (`backchannel` `laugh` `cough` `yawn` `noise` `offscreen`). 태그 목록은 labeling_rules.md 3-3.
- 변환기 규칙: note 가 빈 행만 SPEAKING, 나머지는 무발화이되 태그별 오경보 분석에 쓴다.
- `.gitignore` 를 `data/*` + `!data/labels/` 로 바꿔 라벨 파일은 커밋한다. **2026-09-21 적용**, `data/labels/.gitkeep` 추가.

**이유**
- 제안서 라벨 예시("0:12–0:18 A 발화")가 이 형태다.
- 라벨링 비용이 프레임별의 1/100 이하. 3분·30fps·6인이면 프레임별은 32,400행, 구간은 100~200행.
- 지연 측정에는 구간 시작 시각이 그대로 필요하니 원본이 구간이어야 한다.
- 프레임별 정답은 변환기가 만든다: 예측 CSV 의 박스에 좌석을 붙이고(결정 3), 그 시각에 그 좌석이 라벨 구간 안이면 SPEAKING.

**기각한 대안** 프레임별 박스 라벨(AVA 방식). CVAT 같은 도구가 필요하고 6인 3분에 수만 박스. 검출기가 박스를 이미 주므로 낭비.

**한계** 검출기가 얼굴을 놓친 프레임은 정답에도 박스가 없어 mAP 에 안 잡힌다. 미검출률을 따로 보고한다 (eval_scripts.md §3-4).

### 결정 2. 화자 식별자

**결정** 화면 왼쪽부터 A, B, C… 좌석 기호. 이름·`track_id` 는 쓰지 않는다.

**이유**
- `track_id` 는 12분 라이브에서 2~3명에게 큰 트랙 6개가 붙었다 (findings §G-2).
- 이름은 영상마다 출연자가 바뀌면 매핑을 또 만들어야 한다.
- 정면 고정 카메라·착석 환경(제안서 범위)에서 좌석은 영상 내내 불변. 자리 이동은 범위 밖이므로 촬영 규칙으로 금지한다.

### 결정 3. 좌석 ↔ 화면 위치 매핑

**결정** `data/labels/{영상이름}_seats.csv`
```csv
seat,x1,y1,x2,y2
A,0.05,0.30,0.22,0.65
B,0.28,0.28,0.45,0.63
```
- 0~1 정규화 박스 (AVA 와 같은 규약). 얼굴이 움직일 여유를 두고 얼굴 폭의 2배 정도로 넓게, 서로 겹치지 않게.
- 변환기는 예측 박스의 **중심점이 어느 좌석 박스 안에 있는지**로 좌석을 정한다. 어디에도 안 들어가면 배경 얼굴로 무시.
- 만드는 법: 결과 mp4 의 슬레이트 장면을 보고 손으로 적거나, 예측 CSV 첫 100프레임의 트랙별 평균 박스에서 스크립트로 생성.

**이유** 착석 3~6인은 좌석이 겹치지 않아 중심점 포함만으로 충분하다. `eval_live_csv_map.py` 가 이미 같은 방식(중심점 포함 + IoU)으로 매칭하고 있어 규칙이 하나로 통일된다.

### 결정 4. 동시 발화 표기

**결정** 화자별로 각각 한 행. 두 행의 시간이 겹치면 그 구간이 동시 발화.
```csv
30.00,34.00,A,
33.20,36.00,B,        ← 33.20~34.00 이 동시 발화
```
- 집계 규칙: 겹침 길이 0.3s 미만은 "전환 겹침"으로 보고 동시 발화 통계에서 제외. 값은 `config.yaml eval.overlap_min_s` (labeling_rules.md 3-6 과 동일). 표시 로직은 9/22 결정대로 일단 겹치면 무색, 이 값은 평가 집계에만 쓴다.

**이유**
- `A+B` 같은 복합값은 파서와 집계에 특수 처리가 필요하고 3인 동시를 표현하기 어렵다.
- 라벨러가 화자 한 명씩 듣고 적으면 되어 라벨링이 쉽다.
- 파이프라인의 `color=None` 판정(7.2절)이 "겹침 구간" 계산이므로 같은 데이터로 바로 검증된다.

### 결정 5. STT 자막 저장 (은찬 확인 필요)

**제안** `run_stt.py` 에 `--out scripts/results/{tag}_captions.jsonl` 옵션. 한 줄 = CaptionEvent. (`src/stt`, `scripts/run_stt.py` 는 은찬 담당)
- 영상 파일 평가 시: 영상 오디오를 16kHz mono wav 로 뽑아 넣고 `time_offset=0`. 그래야 예측 CSV 와 시간축이 같다.

**이유** 7.1 시간 정합 검증(자막 구간 vs 발화 구간 겹침)에 자막 파일이 필요하다. stdout 리다이렉트로도 되지만 "CLOVA 연결 완료" 같은 안내 문구가 섞인다.

### 결정 6. 평가 결과 파일

**결정** `scripts/results/{tag}_eval.json` (gitignore) + `docs/eval/results.md` (커밋, 요약 표만).
```json
{
  "video": "20261016_4p_t1.mp4",
  "n_persons": 4,
  "commit": "8c9f50a",
  "config": {"...config.yaml 내용..."},
  "run_asd_args": {"patch": "all", "judge": "sliding", "min_face": 64},
  "labels_sha256": "…",
  "metrics": {
    "ap": 0.0, "false_alarm": 0.0,
    "latency_p50": 0.0, "latency_p90": 0.0, "miss_rate": 0.0,
    "fps_mean": 0.0, "fps_p05": 0.0
  }
}
```

**이유** eval_scripts.md 결정 7. `scripts/results/` 는 커밋되지 않으므로 설정을 결과 안에 동봉해야 재현된다. 라벨 해시는 라벨 수정 뒤 옛 결과가 섞이는 것을 막는다.

### 결정 7. 평가 영상 파일명

**결정** `data/eval/{YYYYMMDD}_{인원}p_{테이크}.mp4`. 예: `20261016_4p_t2.mp4`. 라벨·좌석·결과 파일은 같은 이름에 접미사만 다르게.
- 영상은 git 에 올리지 않으므로 팀 드라이브에 같은 폴더 구조로 두고 README 에 링크.

**이유** 인원별 집계가 파일명의 `_4p_` 를 읽으면 메타 파일이 필요 없다. 날짜는 촬영 조건 추적용.

### 결정 8. DisplayState 의 색 기준 — 9/22 미팅: 현행 유지, 아래는 재검토용 제안

**제안** 색을 `track_id` 가 아니라 **좌석(또는 화면 위치)** 에 붙인다. pipeline 이 `track_id → 좌석 → 색` 으로 결정한다. DisplayState 형식 자체는 바뀌지 않는다 (색 결정 방식만).

**이유** FR-06 "참가자별 고유 색", FR-10 "자막을 화자 색으로". `track_id` 에 색을 붙이면 ID 가 바뀔 때마다 같은 사람의 색이 바뀌고 자막 색도 따라 바뀐다. `run_asd.py` 의 RegionHold 가 이미 위치 기반 유지를 하므로 같은 원리를 쓰면 된다.

**남는 문제** 라이브에서 좌석 매핑을 어떻게 만들지(첫 N초 자동 / 수동 지정)는 은찬·주원이 정한다.

## 4. 남은 일

- 변환기 작성 (eval_scripts.md §3-1). 입력은 결정 1~4 그대로.
- 결정 5(자막 파일)는 은찬 답변 대기. 결정 8 은 현행 유지로 보류.
- README 의 "초안" 표기는 9/22 동의로 제거했다.
