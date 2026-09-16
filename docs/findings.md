# findings.md — ASD 실시간 동작 검증 1차 소견

- **작성일**: 2026-09-08
- **검증자 환경**: Apple M5 (10코어) / 24GB / macOS 26.6.2 / **CPU 전용**
- **대상**: DeepTalk-ASD 0.3.1 (1순위)
- **갱신**: 2026-09-13 — H(mAP 정량 평가) · I(입력 구조/해상도) 섹션 추가
- **한 줄 결론**: **fps·설치·파이프라인은 합격. 단, 이번 실측은 정면 2인 데모 영상 기준이라 "옆모습 판정"(최우선 항목)은 아직 미검증. 팀원과 라이브 세션이 필요.**

---

## A. 이번에 확정된 것 (실측 근거 있음)

1. **설치·실행 가능** → 판단표상 "LASER ASD 전환" 불필요. (setup_notes.md)
2. **모델 자동 다운로드 정상** (46.7MB, SHA256 검증).
3. **화자 판정이 실제로 동작** — `demo.mp4`(정면 2인 대화)에서 트랙별 점수가 산출되고
   발화자가 바뀌면 primary 가 따라 바뀜. 예: `{1: 0.35, 2: 0.875}` → track2 발화.
4. **fps 는 요구치(10fps)를 크게 상회** (아래 표).

### fps 실측 (demo.mp4, 640x360, 얼굴 2개, CPU M5)

| 지표 | append_video(얼굴검출·추적) | 전체 파이프라인(오디오+ASD 포함) |
|---|---|---|
| 평균 | **229.9 fps** | ~183 fps (1581프레임 / 17s) |
| 중앙값 p50 | 240.6 fps | — |
| 하위 5% (p05) | 125.0 fps | — |
| 최소 | 42.1 fps | — |

> 실시간 테두리 강조의 병목은 프레임마다 도는 `append_video`(얼굴검출)다.
> 640x360·2인 기준 평균 230fps, 최악 구간도 42fps → **10fps 대비 여유 매우 큼.**
> 단, 해상도↑·인원↑ 시 선형 이상으로 느려질 수 있어 **다인 라이브에서 재측정 필요**.

---

## B. ⚠️ 아직 검증 못 한 것 (Task 4 = 라이브 다인 세션 필수)

이번 오프라인 데모 영상의 얼굴 각도는 **yaw −6.5°~+9.5° (거의 정면)** 뿐이라,
이 검증의 **최우선 항목인 옆모습/대각선 판정은 데이터 자체가 없다.**

아래는 반드시 사람이 직접 해야 한다 (`run_asd.py --source webcam`):
- 옆사람 보며 말하기(옆모습), 대각선 각도, 2인 동시 발화
- 웃음·하품·음료(무발화 오작동), 고개 끄덕임, 빠른 화자 전환

---

## C. Task 5 결과표 (현재까지)

| 항목 | 측정값 | 비고 |
|---|---|---|
| 평균 fps | **230 (얼굴검출) / 183 (전체)** | demo.mp4, 640x360, 2인, M5 CPU |
| 최소 fps | 42 (얼굴검출) | p05 = 125 |
| 하드웨어 | Apple M5 / 10코어 / 24GB / CPU전용 | GPU 미사용 |
| 정면 얼굴 체감 정확도 | 양호 (발화자 추종 확인) | 정량 라벨링은 미실시 |
| **옆모습 체감 정확도** | **미검증** | **← 최우선. 라이브 세션 필요** |
| 대각선 체감 정확도 | 미검증 | 라이브 필요 |
| 동시 발화 시 동작 | 미검증(구조상 primary/secondary 다중지원은 있음) | 라이브 필요 |
| 웃음·하품 오작동 빈도 | 미검증 | 라이브 필요 |
| 판정 깜빡임 정도 | 낮음(추정) | 0.5s persist 로 완화됨. 정량화 필요 |
| 화자 전환 반응 지연 | 구조상 발화 확정 후 | 아래 D 참고, 체감측정 필요 |
| 얼굴 검출 실패 상황 | demo 에선 없음 | 소형 얼굴/측면에서 재확인 필요 |

---

## D. 설계에 영향 주는 아키텍처 발견 (중요)

**화자 점수는 프레임마다가 아니라 "발화(utterance) 단위 이벤트"로 계산된다.**
- 흐름: 오디오 VAD 가 발화 시작(TURN_CONFIRMED)/종료(TURN_END)를 감지 → 그 순간
  `evaluate(start,end)` 로 해당 구간 화자 점수를 낸다.
- 프레임마다 나오는 것은 얼굴 박스(추적)뿐이고, "말하는 중" 표시는
  마지막 판정 후 **0.5초 persist** 로 유지된다.
- **우리 설계에 시사점**:
  - 지시서 CSV 스키마의 `is_speaking/confidence` 는 프레임 연속값이 아니라
    "직전 발화 판정의 유지 상태 + 그때의 점수"다. (래퍼는 이 방식으로 기록)
  - "화자 전환 반응 지연"은 곧 **VAD 가 발화를 확정하는 지연**에 좌우된다.
    실시간 데모 설정은 `silence_duration_ms=500` 계열 → 반응에 수백 ms 소요.
    → 테두리 켜짐/꺼짐 전환 시간(기획 4.3절)과 직접 연결되는 파라미터.
  - 지시서 원칙 "오디오=발화유무 / 비디오=화자특정" 과 구조가 일치.
    추가로 성문(voiceprint) 융합으로 화면 밖 음성 간섭을 억제한다.

---

## E. 판단 (지시서 4절 기준)

| 결과 | 다음 행동 | 이번 상태 |
|---|---|---|
| fps≥10, 옆모습 양호 | DeepTalk-ASD 로 본 개발 | fps는 충족, **옆모습 미검증** |
| fps≥10, 옆모습 불량 | 자세기반(ASDnB 등) 비교 | 옆모습 결과 나오면 재판단 |
| 설치·실행 불가 | LASER 전환 | 해당 없음(설치 성공) |

→ **잠정 결론**: fps·설치는 통과. **다음 관문은 오직 옆모습.**
   `run_asd.py --source webcam` 으로 3~4인 라이브 2세션 녹화 후 이 표를 확정한다.

---

## F. 미결정 사항 (기획 4.3절 — 임의로 정하지 않고 기록만)

- 동시 발화 시 테두리 개수: 구조상 primary(초록)/secondary(파랑) 구분 가능 → 팀 논의.
- 확신 낮을 때 동작: `evaluate` 점수 임계값(현재 >0 기준) 을 올려 "무지목"으로 둘지.
- 켜짐/꺼짐 전환 시간: VAD `silence_duration_ms`/persist 0.5s 와 직접 연동 → 튜닝 대상.
- 자막 배치: 본 검증 범위 밖.

---

## G-2. 라이브 세션 분석 + 후처리 개선 (2차)

12분 라이브 세션(`results/live_175641.csv`, 17,921행) 분석 결과:

**좋았던 점 — 옆모습이 정면만큼 됨:**
- |yaw|≥45°(옆모습) speaking 비율 **29%** vs 정면(|yaw|<20°) **24%**.
  yaw −84°~+90°(완전 측면)까지 테스트했는데 판정이 무너지지 않음.
  → 이 검증의 최우선 걱정(옆모습)은 **일단 통과**로 보임 (정량 라벨링은 추가 필요).

**불안정의 원인 3가지 (데이터로 확인):**
1. **track_id 흔들림** — 사람 2~3명인데 큰 트랙이 6개(각 600~6400프레임).
   같은 사람이 계속 새 ID로 잡혀 하이라이트가 리셋/깜빡임.
2. **작은/배경 얼굴** — 검출의 28%가 64px 미만.
3. **느슨한 문턱값** — 점수 >0 이면 화자 취급 → 듣는 사람이 0.2~0.35로 오탐.

**정량 효과 — 원래 speaking 판정 5,012건 중:**
- 28% 는 작은 얼굴(<64px)에서 뜬 노이즈
- 57% 는 약한 점수(conf<0.4) 오탐
- **신뢰 판정은 28%뿐 → 나머지 72%가 노이즈.** 이것이 "잘 되는 듯 안 되는 듯"의 정체.

**적용한 후처리 개선 (run_asd.py, 모델 재학습 없음):**
| 옵션 | 기본값 | 효과 |
|---|---|---|
| `--speaking-threshold` | 0.4 | 약한 오탐 제거 (듣는 사람 안 켜짐) |
| `--min-face` | 64 | 배경/작은 얼굴 무시 |
| `--hold` | 0.8s | 위치 기반 유지 → ID 바뀌어도 초록 유지(깜빡임↓) |

- 세 옵션 모두 CLI 로 조절 가능(0=원래동작). demo(깨끗한 케이스)에선 진짜 화자 97% 유지 = 무회귀.
- **주의**: `--min-face` 는 해상도·거리 의존. demo 는 얼굴 43px 라 64 로 두면 다 걸러짐.
  라이브 근접(≥64px)엔 적합. 세팅에 맞춰 튜닝할 것.
- 남은 근본 개선(선택): track_id 안정화(공간 재연결 강화), confidence EMA 스무딩,
  임계값 자동 캘리브레이션.

## G. 부수 관찰
- demo 얼굴 폭이 ~43px 로 문헌상 위험선(64px) 아래였는데도 검출·판정은 됐다.
  다만 이는 정면·근접 조건. 다인 원거리에서 64px 미만 급락 여부는 라이브에서 확인.
- 성문 모델이 중국어(cnceleb) 기반이나, 성문은 화자 "구분/검증"용이라 언어 의존이
  낮다. 그래도 한국어 환경 오검증 여부는 라이브에서 살필 것.

---

## H. mAP 정량 평가 — **가능함** (2026-09-13 추가)

- **한 줄 결론**: DeepTalk-ASD 패키지 자체엔 평가 코드가 없지만, 동봉된 LR-ASD ONNX 의
  **프레임별 점수 경로**를 쓰면 AVA-ActiveSpeaker 공식 mAP 를 낼 수 있다.
  실측 **AP = 0.846** (val 영상 1편 전체, 10,447 박스, M5 CPU).

### H.1 왜 그대로는 안 되는가

| 경로 | 출력 | mAP 가능? |
|---|---|---|
| `asd.evaluate(start,end)` (패키지 공개 API) | 발화구간당 track별 **스칼라 1개** | ❌ 프레임별 점수 없음 |
| `LR_ASD_ONNX/demo_onnx.py` 경로 | **프레임별 점수 (T,)** | ✅ |

리포에 `train*/test*` 스크립트, AVA 데이터셋 로더, 평가 코드는 **하나도 없다**(추론 전용).
`.gitmodules` 에 LR-ASD/TalkNet/LoCoNet 이 서브모듈로 걸려 있으나 clone 시 비어 있다.

### H.2 만든 것 — `eval_ava_map.py`

```
AVA GT CSV(엔티티별 얼굴박스+라벨) → 박스 크롭(112 gray) + 오디오 MFCC
→ LR-ASD ONNX(visual/audio frontend + av backend) 다시간 슬라이딩 추론
→ 프레임별 점수 → AVA 공식 포맷 예측 CSV → ActivityNet 공식 스크립트 → AP
```

### H.3 실측 결과 (AVA val 영상 `1j20qq1JyX4`, 600x480, 29.97fps)

| 조건 | 엔티티 | 박스 | 소요 | **AP** |
|---|---|---|---|---|
| 부분(`--max-entities 40`) | 40 | 3,286 | 62s | 0.778 |
| 전체, `--align rows` | 138 | 10,447 | 245s | 0.835 |
| 전체, **`--align 25fps`** | 138 | 10,447 | **171s** | **0.846** |

> `--align 25fps` 는 이 영상이 **29.97fps** 인데 모델은 25fps 정합을 가정하는 문제
> (오디오/영상 1.2배 어긋남)를 보정한다. **+1.05점, 그리고 30% 더 빠름**
> (25fps 타임라인이 GT 행 수보다 17% 적어서). → **기본값으로 둘 것.**

공개 논문치(LR-ASD ~94% mAP)와의 격차는 (a) 크롭 관례가 원 학습 파이프라인과 다르고
(b) 영상 1편 표본이라는 점에서 나온다. **우리 목적(상대 비교·회귀 감시)에는 충분**하지만,
**논문 수치와 직접 비교할 절대값으로 인용하면 안 된다.**

### H.4 데이터셋 확보

- AVA-ActiveSpeaker **val 라벨**: `s3.amazonaws.com/ava-dataset/annotations/ava_activespeaker_val_v1.0.tar.bz2` (4.9MB)
  → 33개 영상 / **768,307 박스** / 8,015 엔티티
  (SPEAKING_AUDIBLE 192,748 · NOT_SPEAKING 567,815 · SPEAKING_NOT_AUDIBLE 7,744)
  ⚠️ 압축 풀면 내부 디렉터리명이 `ava_activespeaker_test_v1.0` 로 **잘못** 붙어 있다.
     내용은 라벨이 들어있는 val 이 맞다(test 는 라벨 없음).
- **영상 33편 전부 다운로드 가능, 총 18.7GB.** 확장자가 섞여 있어(`.mp4`/`.mkv`/`.webm`)
  `.mp4` 만 시도하면 404 가 난다 → 3종 순차 시도 필요.
- 전체 val 실행 견적: 다운로드 18.7GB + 추론 **약 3.5시간** (768,307행 ÷ 61 rows/s, M5 CPU).

### H.5 막힌 지점 (해결됨)

1. **ActivityNet 평가 스크립트가 `np.float` 사용** → numpy≥1.24 에서 죽는다.
   `perl -pe 's/np\.float(?![0-9_a-zA-Z])/float/g'` 1줄 패치로 해결.
   (`sed -E` 의 `\b` 는 BSD sed 에서 안 먹으니 주의)
2. **예측 CSV 는 GT 와 행 수·박스가 정확히 1:1** 이어야 한다(스크립트가 검증하고 예외를 던짐).
   → 래퍼가 GT 행을 그대로 echo 하고 score 만 덧붙이는 방식으로 처리.
3. 배관 검증: 라벨을 무작위(양성률 0.4)로 넣으면 AP≈0.416 이 나온다
   → 지표가 정상 동작한다는 sanity check 로 사용.

---

## I. 입력 영상 데이터 구조 & 해상도 (2026-09-13 추가)

### I.1 입력 계약

```
asd.append_video(VideoFrame(width, height, type, data), create_time) -> List[FaceProfile]
asd.append_audio(AudioFrame(...),                       create_time) -> Utterance
```

- `VideoFrame.data` 는 **압축 안 된 raw 픽셀 버퍼**. `VideoBufferType` 11종 지원
  (RGBA/ABGR/ARGB/BGRA/RGB24/I420/I420A/I422/I444/I010/NV12).
  실측: 640x360 RGBA → **921,600 bytes/frame** (= W×H×4).
- 영상/오디오는 **완전히 별도 스트림**이고 `create_time`(`time.perf_counter`)으로만 정렬된다.
  오디오는 16bit·mono·16kHz·30ms 청크.

### I.2 `FaceProfile` 실측 덤프 (demo.mp4 640x360, 첫 얼굴)

| 필드 | 실제 값 / 타입 |
|---|---|
| `id` / `track_id` / `face_continue_frame` | 1 / 1 / 2 |
| `face_rectangle` | `{x:134, y:118, width:43, height:40}` |
| `head_pose` | `{yaw:6.40, pitch:-2.22, roll:3.11}` |
| `gender` / `age` / `emotion` | Female / 30-39 years old / happy |
| `face_image` | ndarray **(40, 43, 3)** uint8 BGR |
| `expand_face_image` | ndarray (80, 83, 3) uint8 |
| `five_key_points` | list len=5, 절대좌표 float — 눈2·코1·**입꼬리2** |
| `best_face_image` / `best_face_embedding` | (40,43,3) uint8 / **(512,) float32** |
| `first/appearance/last_appearance_time` | epoch float |

### I.3 내부 변환 (여기가 핵심)

```
face_image (40,43,3) BGR
  → gray → resize 224x224 → five_key_points[3],[4](입꼬리) 중심 112x112 crop
  → video_buffer[track_id] = list[(timestamp, 112x112 uint8)]   # 트랙별 25fps 다운샘플
  → 모델 입력: visual (1, T, 112, 112) / audio MFCC (1, 4T, 13)
```

**어떤 해상도로 넣든 모델이 보는 것은 항상 112x112 흑백 "입 주변" 패치다.**

### I.4 해상도 실험 — **업스케일은 효과 없음**

AVA 동일 영상·동일 40엔티티(3,286 박스)에서 프레임 스케일만 바꿔 측정:

| 프레임 스케일 | 실제 얼굴 폭 | **AP** |
|---|---|---|
| 0.25x (150x120) | 43 px | 0.755 |
| 0.5x (300x240) | 87 px | 0.806 |
| 1.0x (원본 600x480) | 174 px | 0.778 |
| **2.0x 업스케일** (1200x960) | 347 px | **0.773** |

- **2배 업스케일은 오히려 −0.005.** 보간은 정보를 추가하지 않으므로 당연한 결과.
  (40엔티티 기준 ±0.03 은 노이즈 수준 → 0.5x > 1.0x 도 유의미하지 않음)
- **얼굴 폭 ~87px 이상이면 포화.** 43px 까지 떨어져도 −2.3점뿐 → 해상도에 둔감하다.
- 비용: 640x360 → 1920x1080 업스케일 시 `append_video` **213fps → 181fps** (−15%).
  InspireFace 가 내부적으로 고정 크기로 리사이즈해서 증가폭이 완만하다.
- 검출도 견고: demo.mp4 를 320x180(얼굴 21px)로 줄여도 **598개 얼굴 전부 검출**.

**→ 사후 업스케일·초해상도(Real-ESRGAN 등)는 정확도에 도움이 안 되고 CPU 예산만 먹는다.**
의미 있는 변수는 **캡처 해상도**뿐이고, 그마저도 얼굴 폭 ~90px 넘으면 무의미하다.
개선 여력은 해상도가 아니라 **정합(align)·후처리** 쪽에 있다 (H.3 참고).

⚠️ 단서: I.4 의 저해상도 실험은 AVA GT 박스를 그대로 써서 **"검출 실패" 효과가 빠져 있다.**
실제 저해상도 카메라에선 검출 단계에서 놓칠 수 있다(다만 위 320x180 테스트가 부분적으로 보완).

### I.5 재현 방법

```bash
# 0) 데이터·평가 스크립트 준비
curl -O https://s3.amazonaws.com/ava-dataset/annotations/ava_activespeaker_val_v1.0.tar.bz2
tar xjf ava_activespeaker_val_v1.0.tar.bz2
curl -O https://raw.githubusercontent.com/activitynet/ActivityNet/master/Evaluation/get_ava_active_speaker_performance.py
perl -i -pe 's/np\.float(?![0-9_a-zA-Z])/float/g' get_ava_active_speaker_performance.py
curl -O https://s3.amazonaws.com/ava-dataset/trainval/1j20qq1JyX4.mp4   # 241MB

# 1) 실행
source asd-venv/bin/activate                     # Python 3.12
python eval_ava_map.py \
    --video 1j20qq1JyX4.mp4 \
    --gt-csv <val>/1j20qq1JyX4-activespeaker.csv \
    --model-dir ~/.cache/deeptalk_asd \
    --out-dir results/ava_1j20 \
    --eval-script get_ava_active_speaker_performance.py \   # np.float 패치본
    --align 25fps                                # 29.97fps 영상 정합 보정(권장)
# 옵션: --max-entities N(빠른 확인) / --frame-scale S(해상도 실험) / --crop-mode plain
```

---

## J. 성능 개선 실험 & 제안 (2026-09-14 추가)

모두 AVA val `1j20qq1JyX4` 전체(138 엔티티 / 10,447 박스), `--align 25fps`, M5 CPU.
**기준선 = 0.849** (`duration_set 1,2`, TalkNet식 확장 크롭 cs=0.4, 중앙 112).

### J.1 실험 결과

| # | 조건 | AP | Δ | 소요 | 판정 |
|---|---|---|---|---|---|
| — | **기준선** (dur 1,2 / 확장크롭 / 중앙) | **0.849** | — | 48s | |
| A | dur 전체 11개 `[1,1,1,2,2,2,3,3,4,5,6]` | 0.846 | −0.3 | 171s | 3.5배 느리고 이득 없음 |
| B | dur `[1]` | 0.838 | −1.1 | 31s | 최소 구성, 소폭 손실 |
| D | 타이트 bbox(확장 없음) + 중앙 112 | 0.496 | **−35** | | 코 부근만 보임 → 붕괴 |
| **E** | 타이트 bbox + 입 중심 112 **(= 현재 라이브 경로 크롭)** | 0.822 | **−2.7** | | 학습 분포와 다름 |
| **F** | 30fps 카메라 라이브 다운샘플 모의(실효 15fps) | 0.828 | **−2.1** | | 오디오/영상 1.67배 어긋남 |
| G | 25fps 카메라 라이브 다운샘플 모의(실효 17fps) | 0.818 | −3.1 | | 부동소수점 비교로 불규칙 탈락 |
| **H** | **E+F 결합 = 현재 라이브 경로 완전 모의** | **0.799** | **−5.0** | | ← 지금 우리가 쓰는 조건 |
| I | 확장 cs=0.5 (`expand_face_image` 상당) | 0.834 | −1.5 | | E 보다 +1.2 |
| — | 시간 평활(이동평균 5/11/25, 중앙값 5/11) | 0.837~0.846 | ≤0 | 재추론 없음 | 이미 다시간 평균에 포함, 무효 |
| — | 해상도 0.25x~2x (I.4) | 0.755~0.806 | 노이즈 | | 업스케일 무효 |

### J.2 라이브 경로 결함 2개 (실측)

**(1) 프레임 다운샘플 규칙** — [lrasd_onnx.py:162](../DeepTalk-ASD/src/deeptalk_asd/speaker_detector/lrasd_onnx.py#L162)
"마지막 보관 프레임과 간격 ≥ 1/25초면 보관" 규칙이라 입력 fps 에 따라 실효 fps 가 널뛴다:

| 입력 fps | 버퍼 실효 fps | 모델(25fps) 대비 어긋남 |
|---|---|---|
| 24 | 24.0 | 1.04x |
| **25** | **17.0** | 1.47x (0.04 == 0.04 부동소수점 비교 실패) |
| **30 (일반 웹캠)** | **15.0** | **1.67x** |
| 60 | 20.0 | 1.25x |

격자 기반("다음 격자 시각 ≥ 이면 보관, 격자 += 0.04")으로 바꾸면 모든 입력에서 정확히 25fps.
`evaluate()` 시 시간 기준 재샘플(우리 `--align 25fps`)로 해도 동일 효과.

**(2) 크롭 관례** — [lrasd_onnx.py:214](../DeepTalk-ASD/src/deeptalk_asd/speaker_detector/lrasd_onnx.py#L214)
학습(AVA/TalkNet)은 "bbox 를 1.4~1.5배 확장 → 224 → 중앙 112 = 얼굴 전체". 라이브 경로는
"타이트 bbox → 224 → 입 중심 112 = 얼굴 하반부 2배 확대". 분포가 달라 −2.7.
`FaceProfile.expand_face_image`(이미 있음) → gray → 224 → 중앙 112 로 바꾸면 회복.

### J.3 제안 (우선순위)

| 순위 | 항목 | 기대 효과 | 비용 | 근거 |
|---|---|---|---|---|
| **1** | 프레임 리샘플 격자 기반으로 수정 | **+2~3 AP**, 카메라 fps 무관하게 안정 | 10줄, 래퍼 monkeypatch 가능 | F/G/H |
| **2** | 크롭을 학습 관례(확장 bbox + 중앙)로 | **+2.7 AP** | 10줄 + `FaceData` 에 `expand_face_image` 전달 | E/I |
| 3 | `duration_set` = `[1,2]` 유지, 전체 세트 쓰지 말 것 | 정확도 동일, 3.5배 빠름 | 0 (현재 기본값) | A/B |
| 4 | 판정 단위 개선: 발화 끝에 한 번 스칼라 → **주기적(≈0.5s) 슬라이딩 평가 + 최근 구간 프레임 점수** | 화자 전환 지연↓, 깜빡임 제어 가능 | 래퍼 설계 변경 | D절, `np.round(…,1)` 양자화도 제거 |
| 5 | **우리 데이터 mAP 측정 체계**: 라이브 세션 녹화 → AVA CSV 포맷 라벨 → `eval_ava_map.py` | 옆모습/한국어 정량화, 이후 모든 튜닝의 잣대 | 라벨링 도구 + 반나절 라벨링 | H절 하네스 재사용 |
| 후순위 | 모델 교체(LoCoNet/TalkNet) · 파인튜닝 | 논문상 1~2점 | ONNX 재수출, 학습 인프라 | 전처리 손실 5점 회수 후 재판단 |
| **하지 말 것** | 해상도 업스케일/SR, 추가 시간 평활 | 0 또는 음수 | | I.4, J.1 |

> 1+2 를 적용하면 현재 라이브 조건(H: 0.799)에서 기준선(0.849)까지 **약 +5 AP** 를
> 모델 변경 없이 회수한다. 이 둘이 끝난 뒤에야 모델 교체 논의가 의미 있다.

### J.4 패치 스케치 (래퍼 monkeypatch 용)

```python
# (1) 격자 기반 리샘플 — LRASDOnnxSpeakerDetector.append_video 의 간격 검사 교체
nxt = self._next_grid.get(track_id, create_time)
if create_time + 1e-6 < nxt:
    continue
# 카메라 끊김 후 복귀 시 격자 재정렬
self._next_grid[track_id] = (create_time if create_time - nxt > self._min_frame_interval else nxt) \
                            + self._min_frame_interval

# (2) 학습 관례 크롭 — _extract_mouth_image 교체 (asd.py 에서 expand_face_image 를 FaceData 로 넘겨야 함)
gray = cv2.cvtColor(face_data.expand_face_image, cv2.COLOR_BGR2GRAY)
gray = cv2.resize(gray, (224, 224))
return gray[56:168, 56:168]
```

---

## K. 패치 적용 결과 (2026-09-14)

§J 제안 1·2 를 **pip 패키지 수정 없이** [asd_patches.py](asd_patches.py) monkeypatch 로 적용했고,
[run_asd.py](run_asd.py) 는 기본값으로 이를 켠다 (`--patch all|resample|crop|none`, `none` = 원래 동작).

### K.1 단위 검증

| 항목 | 결과 |
|---|---|
| 격자 리샘플: 입력 24/25/29.97/30/50/60 fps | 실효 24.0 / **25.0** / 24.9 / **25.0** / 25.0 / 25.0 fps (원래: 24/17/—/15/21/20) |
| 카메라 끊김(2초) 후 복귀 | 격자 재정렬 정상 (6초 유효 입력 → 150 프레임) |
| 크롭 시각 확인 | [results/crop_compare.png](results/crop_compare.png) — 좌: 원래(입 확대) / 우: 패치(학습 관례, 코~턱) |
| fps 비용 | demo.mp4 229.5 → 222.9 fps (−3%, 원본 프레임 재변환 1회 추가) |

### K.2 실제 라이브 경로 end-to-end A/B (AVA 영상 5분 구간, `run_asd.py` 그대로 실행)

`eval_live_csv_map.py` 로 래퍼 CSV(InspireFace 검출·추적 → 발화단위 evaluate → 유지 점수)를
GT 와 IoU 매칭(중심점 포함 + IoU≥0.25, 매칭률 88.3%)해 공식 AP 계산. `--min-face 0 --hold 0 --speaking-threshold 0`.

| 조건 | AP (GT 전체) | AP (매칭 행만) |
|---|---|---|
| `--patch none` (원래) | 0.456 | 0.463 |
| **`--patch all`** | **0.470** | **0.481** |
| Δ | **+1.5** | **+1.8** |

> ⚠️ 첫 측정(0.488→0.520, +3.2)은 §L-1 시간축 결함 상태에서 나온 값이라 **폐기**.
> 벽시계 persist 가 미디어 시간 수 초로 늘어나 점수가 실제보다 오래 붙어 있었다.
> 위 표는 시간축 수정 후 재실행값. 패치 효과(+1.5~1.8)는 하네스 예측(+2~5)의 하한 근처.

- 모델·재학습 없이 회수. 절대값이 더 낮아진 것은 버그 수정으로 "유지 0.5초" 가 정직해진 결과.
- 절대값(≈0.47)이 §H(0.85)보다 크게 낮은 이유는 라이브 경로가 **발화당 스칼라 1개를 0.5초 유지**하는
  구조라 프레임별 변화를 못 따라가기 때문(점수 없는 행 17~18%) → §J.3 제안 4(슬라이딩 평가)의 근거.
  **이 구조 차이(0.85 vs 0.47)가 지금 남은 가장 큰 손실이다.**
- demo.mp4(발화 1개) 단일 판정 마진: (−0.41, +1.04) → (−1.02, +1.88). 방향 일치.

### K.3 테스트 중 발견한 함정 (재현 시 주의)

1. **`ffmpeg -c copy -ss` 로 자른 세그먼트는 영상 pts −3.1s, 오디오 pts −1.0s 에서 시작**한다.
   cv2 는 음수 pts 프레임을 버리고 ffmpeg 오디오 추출은 안 버려서 **1초 어긋난 채** 평가됐다
   (첫 시도 매칭률 33%). → 반드시 **재인코딩**(`-ss 900 -i … -c:v libx264 -c:a aac`)으로 자를 것.
2. `ex_video.mp4` 는 **오디오 트랙이 없어** ASD 입력 불가.
3. demo.mp4 는 VAD 가 64초 전체를 발화 1개로 봐 판정 이벤트가 1회뿐 → A/B 용으로 부적합.
4. `--min-face 64` 기본값이면 demo.mp4 얼굴(43px)은 전부 무시되어 is_speaking 0%.

### K.4 미적용 (다음 단계)

- 제안 4 슬라이딩 평가 / `np.round(…,1)` 제거 — 래퍼 설계 변경, 별도 작업.
- 제안 5 우리 데이터 라벨링 — 도구·세션 필요.

---

## L. 코드 검토·수정 (2026-09-14)

`asd_verification/` 전체(run_asd.py · asd_patches.py · eval_ava_map.py · eval_live_csv_map.py · run_live.command)를
읽고 pyflakes 정적 검사 + 실행 검증. 발견·수정한 결함:

| # | 위치 | 결함 | 영향 | 수정 |
|---|---|---|---|---|
| 1 | run_asd.py `SpeakingStateTracker` / `RegionHold` / `process_faces` | 발화 유지(persist 0.5s)·공간 유지(hold)·CSV timestamp 가 **벽시계**(`perf_counter`/`time.time`) 기준 | 오프라인 처리(200~500fps)에서 "0.5초 유지"가 **미디어 시간 수 초**로 늘어남 → 오프라인 CSV 의 is_speaking 비율이 처리 속도에 따라 달라짐 | 소스 시간축 `now` 를 인자로 주입. video=`t0+미디어초`, webcam=`perf_counter`. CSV timestamp: video=미디어 초, webcam=epoch |
| 2 | 패키지 `_cleanup_old_tracks` (asd_patches 에서 대체) | 트랙 만료 5s 를 벽시계로 판단 | 실시간보다 **느리게** 처리되면 create_time 이 뒤처져 트랙이 stale 로 삭제 → evaluate 결과 없음 | `create_time` 기준 만료로 교체 (`_cleanup_stale_by_timeline`) |
| 3 | run_live.command | venv 경로가 사라진 옛 scratchpad | 더블클릭 실행 즉시 실패 | `$HERE/../asd-venv` (환경변수 `ASD_VENV` 로 덮어쓰기), 없을 때 설치 절차 출력. pyaudio 도 venv 에 설치 |
| 4 | run_asd.py `AudioThread` | `_run=True` 를 `run()` 안에서 설정 | `start()` 직후 `stop()` 이 호출되면 플래그가 다시 켜져 **영원히 안 멈춤** | `__init__` 에서 설정 |
| 5 | run_asd.py `extract_audio` | 오디오 트랙 없는 영상 → ffmpeg 덤프 800자 | 원인 파악 어려움 (`ex_video.mp4` 사례) | "오디오 트랙이 없는 영상" 메시지로 분기 |
| 6 | run_asd.py / eval_live_csv_map.py | 미사용 import 3건 (`sys`, `traceback`, `numpy`) | pyflakes 경고 | 제거 |

검증:
- pyflakes: 4개 스크립트 모두 경고 0.
- demo.mp4 오프라인: timestamp 0.04~63.20(미디어 초), is_speaking 48.5% (원래 demo_raw 와 동일 → 회귀 없음).
- AVA 5분 구간 라이브 경로 A/B 재실행 → §K.2 표 갱신.

검토했지만 그대로 둔 것(설계 선택):
- webcam 저장 영상은 25fps 고정 `VideoWriter` → 실제 루프 속도와 달라 재생 속도가 어긋날 수 있음. 분석은 CSV 기준이라 영향 없음.
- TURN_CONFIRMED 후 TURN_END 가 안 오면(demo.mp4 처럼 긴 발화) persistent 하이라이트가 유지됨 — 데모 원본 로직과 동일.
- 패치 2 가 프레임을 BGR 로 한 번 더 변환(≈1ms/frame, −3% fps) — 검출기 내부 변환 결과를 재사용하려면 패키지 수정이 필요해 보류.

---

## M. 제안 4 적용: 슬라이딩 판정 (2026-09-14)

### M.1 구현
- [asd_patches.py](asd_patches.py) `evaluate_frames(asd, start, end)` — 창 안의 트랙별 **프레임별** 점수.
  패키지 `evaluate()` 는 발화당 스칼라 1개만 주므로 새로 작성. 오디오 임베딩 1회 + 트랙별 visual/backend.
  ⚠️ ONNX 배치는 쓰지 말 것: visual_frontend **B=1 39ms → B=2 210ms** (배치가 5배 느림, 실측).
- [run_asd.py](run_asd.py) `SlidingJudge` — VAD 가 발화 중일 때 `interval` 마다 최근 `window` 초를 평가,
  `recent` 초 평균을 트랙 점수로. 켜짐/꺼짐 히스테리시스(on 0.4 / off 0.0), 발화 종료 후 `hold` 지나면
  점수·상태 전부 해제(**silence_clear**). `--judge sliding|utterance` 로 전환, 기본 sliding.
- 임계값 근거: AVA 프레임 점수 분포에서 F1 최대점 = **+0.4** (prec .758 / rec .793). §M.4

### M.2 결과 (AVA 5분 구간, 실제 라이브 경로, `eval_live_csv_map.py`)

| 판정 방식 | AP | 비고 |
|---|---|---|
| utterance (원래, 패치 1·2 적용) | 0.470 | 발화당 스칼라 1개, 0.5s 유지 |
| sliding (창1/최근0.5/주기0.3) | 0.620 | +15.0 |
| **sliding + silence_clear** ← 기본값 | **0.717** | **+24.7**, tick 100ms |
| sliding + clear, 창 2.0 | 0.712 | 이득 없고 비용 2배 |
| sliding + clear, 주기 0.2 / 최근 0.3 | 0.728 | +1.1, tick 수 1.4배 (4인 라이브면 코어 50%) |
| sliding + clear, 창 2.0 / 최근 1.0 | 0.663 | 평활 길면 손해 (전환 지연) |

- **0.47 → 0.72**. 성공 기준(0.65) 통과. 모델 잠재력(0.85)과의 남은 격차 0.13.
- silence_clear 의 +9.7 은 "발화 끝난 뒤 마지막 점수가 영원히 남는" 결함 제거분 — **원래 utterance 경로에도
  같은 결함이 있었다**(latest_conf 미해제). 제품 동작으로도 옳다(침묵 = 테두리 꺼짐).
- 비용: tick 당 ≈100ms(트랙 2개 평균, 트랙당 ≈40ms) × 0.3s 주기 → 코어 1개의 ~33%. 4인이면 ~55%.
  append_video 는 400fps 로 여유. 부족하면 `--eval-interval 0.4` 또는 `--eval-window 0.6`.

### M.3 UX 상 의미 (기획 4.3절)
- 화자 전환 반응: VAD 확정 대기 → **0.3s 주기 갱신** (recent 0.5s 평균이라 체감 ≈0.3~0.5s).
- 깜빡임: 히스테리시스(on .4 / off .0) + hold 0.6s. RegionHold(`--hold`) 는 보조로 유지.
- 동시 발화: 상태가 켜진 트랙 여러 개 가능, 최고점 = primary(초록) 나머지 secondary(파랑).

### M.4 임계값 근거 (AVA 프레임 점수, dur[1,2])

| thr | prec | recall | F1 |
|---|---|---|---|
| 0.0 | .660 | .875 | .752 |
| 0.2 | .720 | .836 | .773 |
| **0.4** | .758 | .793 | **.775** |
| 0.6 | .799 | .732 | .764 |

SPEAKING 중앙값 +1.47, NOT 중앙값 −0.5 부근 → on 0.4 / off 0.0 이 자연스러운 히스테리시스 폭.

### M.5 남은 것
- 웹캠 라이브에서 체감 확인(전환 지연·깜빡임) — 이번엔 오프라인 AVA 로만 검증.
- 성문(voiceprint) 융합은 슬라이딩 경로에 없음. 화면 밖 음성 억제가 필요하면 추가 검토.
- 남은 격차 0.13 의 후보: 검출 실패 행(매칭 87%), VAD 가 놓치는 발화 시작 구간, 성문 융합.
