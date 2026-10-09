# Glitter 서비스 설계 보고서

| 항목 | 내용 |
|---|---|
| 과목 | 캡스톤디자인(1) 02분반 |
| 팀 | 7조 Glitter — 청각장애인을 위한 실시간 화자 시각 강조 시스템 |
| 팀원 | 김상민 20241230 · 이은찬 20236115 · 종주원 20232171 |
| 제출일 | 2026-10-09 |
| 문서 기준 | 코드 커밋 `44647d1` (main, 2026-10-05) · 제안서(2026-09-11) · 1차 멘토링 보고서(2026-09-25) |

> 과제 요건 대응. **항목 1 서비스 전체 플로우 → §2**, **항목 2 전체 서비스 구조 설계 → §3**. §4·§5 는 지난주 피드백(체크포인트·방향성)에 대한 보강이다. 모듈별 상세 설계 전문, 실행 명령, 저장 포맷 명세는 내부 기준 문서 `docs/design/service-design.md` 에 있고 이 제출본은 그 요약이다.
>
> 표기 규칙. 수치 뒤 괄호는 출처 파일(`config.yaml` 키 또는 코드 파일). `[확인 필요: …]`는 코드·실측으로 확인하지 못한 항목. `[미확인]`은 코드 사실 정리(`docs/design/codebase_facts_2026-10-07.md`)에서 확인 못 한 항목을 그대로 둔 것. 각주 ¹²³은 1차 멘토링 보고서와 코드가 다른 곳.

---

## 1. 문서 개요

### 1.1 목적

- 이 문서는 Glitter 의 **구현·디버그·중간 데모(9주차, 10/30)의 기준**이다. 구현을 설명하는 문서가 아니라, 구현이 따라가야 할 설계를 적는다.
- 따라서 코드가 설계 원칙과 다른 곳은 설계를 기준으로 적고, 코드 쪽을 **"현재 미준수, 수정 예정"** 으로 분리해 표시한다(§3.1 설계 원칙 표, §5.2).
- 각 모듈이 무엇을 받고 무엇을 내보내는지(§3.2, §3.3), 어느 단계에서 무엇을 보면 정상인지(§4)를 정의한다.
- 문서가 답해야 하는 지난주 피드백 4가지와 대응 절:

| 피드백 | 답하는 절 |
|---|---|
| 화면 개략설계 | §3.1 개략 설계, §3.4 화면 설계(개략) |
| 상세설계 | §3.2 모듈별 상세 설계, §3.3 데이터 설계, §3.4 화면 설계(상세), §3.5 외부 인터페이스 |
| 문서화(구현 기준이 되는 문서) | 본 문서 전체. 특히 §3.3 데이터 형식, 부록 A config 키 설명 |
| 디버그 방향성과 체크포인트 | §4 체크포인트 설계(단계별 체크포인트, 디버그 가이드, 측정 체크포인트) |

### 1.2 범위

제안서 5장 범위. 범위는 **문제가 발생하는 대표 상황(대면 다자 토론)을 기준으로 설정**한 것이다.

| 구분 | 내용 |
|---|---|
| 대상 상황 | 정면 착석형 토론, 참가자 3~6인, 실내, 화면 안에 보이는 화자 |
| 입력 | 고정 카메라 1대 + 마이크 1개 (음원 방향 정보 사용 안 함), GPU 없이 CPU 실시간 (NFR-04, NFR-06) |
| 출력 | (a) 발화자 테두리 발광 (b) 화면 한 곳에 모은 자막, 자막은 화자 테두리 색으로 구분 |
| 화자 판정 | DeepTalk-ASD 0.3.1 (InspireFace 얼굴 검출·추적 → Silero VAD → LR-ASD ONNX 음성·입 움직임 결합 판정). 목소리 임베딩(WeSpeaker) 융합은 **설계안·미구현**(§3.2.6) |
| 음성 인식 | 네이버 클로바 Speech gRPC 스트리밍 |
| 범위 밖 | 이동 중 상황, 대형 강의실, 화면 밖 화자, 감정·억양 전달, 스마트 글래스(향후 방향으로만 언급) |
| 요구사항 ID | FR-01~FR-12, NFR-01~NFR-07 (제안서 6장). 모듈 매핑은 §3.1 모듈 책임 표 |

### 1.3 용어 정의

| 용어 | 정의 (이 문서에서의 의미) |
|---|---|
| ASD (Active Speaker Detection, 능동 화자 검출) | 얼굴 영상(입 움직임)과 음성을 결합해 "이 얼굴이 지금 말하는가"를 판정하는 것. 본 시스템은 LR-ASD ONNX 모델이 프레임별 **로짓 점수**를 낸다 |
| VAD (Voice Activity Detection, 음성 구간 검출) | 음성 신호에서 사람 말소리가 있는 구간을 찾는 것. Silero VAD, 패키지 내장 |
| STT (Speech-To-Text, 음성 인식) | 음성을 문장 텍스트로 바꾸는 것. 클로바 Speech gRPC |
| track_id | 얼굴 추적 ID. 이 문서·코드의 `track_id` 는 InspireFace 가 **얼굴 임베딩으로 재식별한 `FaceProfile.id`** 이며, 패키지의 원시 `track_id` 와 다른 필드¹ |
| 발화 이벤트 `SpeakerEvent` | "트랙 X 가 구간 [t_start, t_end) 에서 점수 s 로 말했다" 는 프레임 단위(1/25초) 기록. ASD 모듈의 출력이자 파이프라인의 입력 (§3.3) |
| 자막 이벤트 `CaptionEvent` | STT 가 돌려준 문장 하나 (구간 + 텍스트) |
| 표시 상태 `DisplayState` | 한 프레임에 UI 가 그려야 할 것: 활성 화자 목록 `active` + 자막 목록 `captions`. 파이프라인의 출력, UI 의 입력 |
| 히스테리시스 | 점등·소등 전환에 서로 다른 문턱을 두어 깜빡임을 막는 것. 본 시스템은 "임계 이상 3프레임 연속 → 점등 / 미만 5프레임 연속 → 소등" |
| 임계값 (`on_thr` / `off_thr`) | ASD 로짓 점수의 점등 문턱 0.4 / 소등 문턱 0.0 (`config.yaml asd`) |
| 저확신 | 점수가 `on_thr` 미만인 상태. 설계 원칙상 이때는 아무도 표시하지 않는다 |
| 동시 발화 | 두 트랙의 발화 이벤트 구간이 겹치는 것. 자막 정합에서는 1프레임이라도 겹치면 동시 발화로 본다(`matcher.py`). 평가 집계에서는 0.3초 이상 겹침만 동시 발화로 센다(`eval.overlap_min_s`) |
| 오경보율 (NFR-02) | 정답 라벨상 아무도 말하지 않거나 다른 사람이 말하는데 테두리가 켜진 **프레임의 비율**(화면 기준) |
| 표시 지연 (NFR-03) | 정답 발화 시작 시각 → 그 화자 테두리 점등 시각. **p90** 으로 보고 |
| 틱 (평가 주기) | ASD 점수 산출 1회. `asd.eval_interval 0.3` 초마다 최근 `eval_window 1.0` 초 창을 평가 |
| mAP / AP | 프레임·얼굴 단위 ASD 판정의 평균 정밀도. AVA-ActiveSpeaker 공식 스크립트로 계산 |

---

## 2. 서비스 전체 플로우 (과제 항목 1)

### 2.1 사용자 관점 플로우

**세팅 → 토론 중 → 종료** 순서로, 사용자가 보는 화면 변화를 적는다.

| 단계 | 사용자가 하는 일 | 화면·터미널에 보이는 것 |
|---|---|---|
| ① 배치 | 카메라를 정면 고정, 전원 얼굴이 화면 안에 들어오고 얼굴 폭 64px 이상 확보(6인이면 카메라를 가까이). 마이크는 테이블 중앙 | — |
| ② 사전 확인 | `python scripts/run_pipeline.py --check --no-stt --show` | "ASD 모델 / 파이프라인 설정 확인 완료"(10/8 부터 문구 변경. `--check` 는 `--source`·`--show` 와 같이 줘도 장치·API·화면을 열지 않음). 장치·API 미사용 |
| ③ 실행 | `python scripts/run_pipeline.py --show [--duration N] [--microphone K]` (STT 포함 시 `.env` 의 `CLOVA_STREAM_SECRET_KEY` 필요, 과금) | UI 창 1개. 시작 직후엔 아무 테두리도 없고 자막 패널도 없음. 터미널에 1초마다 `[진행] t초 / 처리 영상 N / 건너뛴 영상 M / 음성 s초` |
| ④ 참가자 입장 | 착석 | 얼굴마다 트랙이 생기지만 화면·터미널에는 아직 아무것도 없음. `[화자 감지] track_id=… color=…` 는 **누군가 처음 말할 때** 그 순간 화면에 보이는 모든 트랙에 대해 1회씩 출력된다(SpeakerEvent 는 VAD 발화 구간에서만 생성되므로) |
| ⑤ 누가 말함 | A 가 발화 | 발화 시작 후 짧은 지연 뒤 A 의 **몸 윤곽**을 따라 A 색 네온 테두리 점등. 자막은 문장이 끝난 뒤(최대 3초) 하단 중앙 패널에 A 색 테두리로 표시 |
| ⑥ 화자 교체 | B 가 이어 말함 | A 테두리 소등, B 테두리 점등. 자막 패널은 최근 3개까지 세로 적층, 각 자막은 자기 화자 색 |
| ⑦ 침묵 | 아무도 말 안 함 | 테두리 전부 소등. 자막은 받은 뒤 5초 후 사라짐 |
| ⑧ 동시 발화 | A·B 동시에 말함 | 조건을 만족하는 사람은 둘 다 테두리 점등. 겹친 구간 자막은 **중립색(무색)** |
| ⑨ 5분 경과 | — | STT 스트림이 자동 교체됨. 교체 순간의 문장은 둘로 나뉠 수 있음. 테두리는 영향 없음 |
| ⑩ 종료 | `--duration` 도달, 또는 창에서 Q/Esc | 마지막 판정·자막 flush 후 종료(Q/Esc 로 끝내면 flush 생략). 웹캠·파일 모드 모두 `scripts/results/` 에 `{tag}.csv`·`{tag}_fps.txt`·`{tag}_captions.jsonl` 저장(웹캠은 10/8 커밋 `31e9369` 부터, timestamp 는 epoch 초) |

### 2.2 시스템 관점 엔드투엔드 플로우

프레임 1장 / 음성 청크 1개(30ms)가 들어와 화면에 그려질 때까지. 영상 경로와 음성 경로는 `pipeline_adapter._evaluate()` 에서 합쳐진다.

```mermaid
flowchart TB
  subgraph IN["입력 (run_pipeline.py)"]
    CAM["카메라 프레임<br/>640×480 BGR, 장치 fps"]
    MIC["마이크 PCM<br/>16kHz mono int16, 30ms"]
  end

  subgraph ASD["ASD 모듈 (src/asd, ASDWorker 스레드)"]
    direction TB
    FD["InspireFace 검출·추적<br/>→ FaceProfile[] (id, bbox, head_pose)"]
    CROP["패치 2: talknet_crop<br/>bbox 1.4배 → 224 gray → 중앙 112"]
    RS["패치 1: 25fps 격자 리샘플<br/>→ 트랙별 video_buffer"]
    VAD["Silero VAD<br/>turn_state → 발화 구간 speech[]"]
    AB["오디오 버퍼 적재"]
    EV{"합류: _evaluate()<br/>0.3초마다, 창 1.0초"}
    SC["패치 3: evaluate_frames<br/>MFCC + visual_frontend + av_backend<br/>→ 트랙별 프레임 로짓"]
    GATE["게이팅<br/>얼굴 폭 ≥ 64px · 박스 0.5초 이내<br/>· VAD 발화 구간과 겹치는 프레임만"]
    SE["SpeakerEvent[]<br/>(1/25초 단위)"]
  end

  subgraph STT["STT 모듈 (src/stt, gRPC 스레드)"]
    Q["100ms 큐"]
    GRPC["클로바 NestService/recognize<br/>양방향 스트리밍, 270초마다 교체"]
    CE["CaptionEvent[]<br/>(문장 단위)"]
  end

  subgraph PIPE["파이프라인 (src/pipeline, 메인 스레드)"]
    STEP["Pipeline.step(now)"]
    COLOR["색 배정<br/>track 첫 등장 순 6색"]
    STAB["SpeakerStabilizer<br/>on 0.4×3프레임 / off 0.0×5프레임"]
    MATCH["match_speaker<br/>자막–발화 최다 겹침, 겹치면 None"]
    DS["DisplayState<br/>active[] + captions[]"]
  end

  subgraph UI["UI 모듈 (src/ui, 메인 스레드)"]
    SEG["PP-HumanSeg 분할 (15fps 캐시)<br/>→ 얼굴 기준 사람별 마스크"]
    NEON["네온 외곽선<br/>(마스크 외곽, 실패 시 bbox 실루엣)"]
    CAP["자막 패널<br/>하단 중앙, 최대 3개"]
    OUT["합성 프레임 → 창"]
  end

  CAM --> FD --> CROP --> RS --> EV
  MIC --> AB --> EV
  MIC --> VAD --> EV
  MIC --> Q --> GRPC --> CE
  EV --> SC --> GATE --> SE
  SE --> STEP
  CE --> STEP
  STEP --> COLOR --> STAB --> DS
  STEP --> MATCH --> DS
  DS --> NEON
  CAM --> SEG --> NEON --> CAP --> OUT
```

**그림 1.** 시스템 관점 엔드투엔드 플로우. 영상 경로(검출·추적 → 크롭 → 리샘플)와 음성 경로(VAD / 오디오 버퍼)는 `_evaluate()` 에서 합쳐지고, STT 경로는 같은 PCM 을 받아 독립적으로 흐른 뒤 `Pipeline.step()` 에서 발화 이벤트와 만난다.

경로별 핵심 사실 (`codebase_facts` §2.2):

- **영상 경로**: BGR → RGB → `VideoFrame` → `ASD.append_video` → InspireFace(검출 신뢰도 0.5) → 각 얼굴에 `talknet_crop` 을 `FaceData.asd_crop` 으로 실어 `LRASDOnnxSpeakerDetector.append_video`(25fps 격자 리샘플) → 트랙별 `video_buffer[track] = [(112×112 gray, t), …]`. 어댑터는 `boxes[id] = (bbox, t)`, `last_faces` 갱신.
- **음성 경로**: `AudioFrame(16kHz mono)` → `ASD.append_audio` → ① 오디오 버퍼 적재 ② Silero VAD → `turn_state`. 상태가 TURN_START/CONTINUE/CONFIRMED/SILENCE/END 면 `speech.append((t, t_end))`.
- **합류**: `end = min(audio_end, video_end)`. 직전 평가 끝에서 `eval_interval 0.3` 초 이상 지났고 `end ≥ min_window 0.3` 이면 `evaluate_frames(detector, end − 1.0, end)` → 트랙별 (25fps 타임라인, 로짓, valid). 트랙마다 박스가 `face_max_age 0.5` 초 안에 있고 폭 ≥ `min_face_px 64` 이면, **VAD 발화 구간과 겹치는 프레임만** `SpeakerEvent{t_start, t_end = t_start + 1/25, track_id, score, bbox}` 생성. 즉 SpeakerEvent 는 0.3초마다 묶음으로, 1/25초 단위로 나온다.
- **STT 경로**: 웹캠은 `AudioFanout.feed` 가 같은 PCM 을 `ClovaSTT.feed` 에도 전달, 파일 모드는 `run_file` 이 직접 feed. 100ms 큐 → gRPC → 응답 → `CaptionEvent{t_start, t_end, text}`. 메인 스레드가 `client.poll()` 로 수거.
- **파이프라인**: `step(now)` = `_advance(now)`(history 30초·자막 5초 만료) → `push_speaker`(색 배정, `stabilizer.push`, history 적재) → `push_caption(received_at = now)` → `snapshot(now)`(자막마다 `match_speaker` → 색, `active = stabilizer.snapshot(now)`).
- **UI**: `ui.render(frame, state, faces)` (§3.2.10).

### 2.3 시나리오별 플로우

각 시나리오를 **설계 기준 동작**과 **현재 코드 동작**으로 나눠 적는다. 둘이 다른 곳은 굵게 표시하고 §5.2 미결 사항으로 올린다.

#### S1. 단일 화자가 말하기 시작

```mermaid
sequenceDiagram
  participant M as 마이크/VAD
  participant A as ASD 어댑터
  participant S as Stabilizer
  participant P as Pipeline
  participant T as STT
  participant U as UI
  M->>A: 음성 확률 ≥ 0.5 → TURN_START<br/>(prefix 300ms, min_voice 200ms)
  Note over A: 다음 0.3초 틱에서 창 1.0초 평가
  A->>S: SpeakerEvent (track=A, 1/25초 단위, score)
  S->>S: score ≥ 0.4 가 3프레임 연속 (gap ≤ 0.12초)
  S->>P: active = [A]
  P->>U: DisplayState{active:[A], captions:[]}
  U->>U: A 색 네온 테두리 점등
  Note over T: 문장 종료(EPD gap 800ms / 최대 3000ms) 후 응답
  T->>P: CaptionEvent{t_start, t_end, text}
  P->>P: match_speaker: 자막 구간과 최다 겹침 트랙 = A
  P->>U: captions:[{text, color: A색}]
  U->>U: 하단 패널에 A 색 자막
```

**그림 2.** S1 단일 화자 시작. 테두리는 점수 기준으로 먼저 켜지고, 자막은 문장이 끝난 뒤 도착해 사후 정합된다.

| 구분 | 내용 |
|---|---|
| 설계 기준 | 발화 시작 → 500ms 이내 테두리 점등(NFR-03). 자막은 문장 단위 도착 후 그 화자 색 |
| 현재 코드 | 위 시퀀스 그대로. 점등까지 이론 지연 = VAD `min_voice` 0.2초 + 평가 틱 대기 0~0.3초 + 3프레임 0.12초 = **0.32~0.62초**(렌더·큐 지연 제외, 패키지 기본값·config 계산치)². 실측 없음 |
| 확인 지점 | §4.1 "후처리", §4.4 표시 지연 |

#### S2. 화자 교체 A → B

| 시각 | A 트랙 | B 트랙 | 화면 |
|---|---|---|---|
| A 발화 중 | active, 점수 ≥ 0.4 | 미등록 또는 비활성 | A 테두리 |
| B 가 말 시작, A 가 멈춤 | 점수 < 0.0 프레임 5개 연속(`off_frames 5`) **또는** 마지막 이벤트 끝에서 `stale_seconds 0.8` 경과 → 소등 | S1 과 동일하게 3프레임 연속 ≥ 0.4 → 점등 | 전환 구간에서 둘 다 조건을 만족하면 **둘 다 켜질 수 있음** |
| B 발화 중 | 삭제됨(0.8초 경과 시 `snapshot` 이 트랙 제거) | active | B 테두리 |

- 설계 기준: FR-06 "발화자 바뀌면 표시 이동". 전환 겹침은 평가에서 0.3초 미만이면 동시 발화로 세지 않는다.
- 현재 코드: 위 표 그대로. A 의 자막이 화면에 남아 있는 동안 **UI 가 A 테두리를 계속 그린다(10/5 보정 a, 현재 미준수)** → §3.1 설계 원칙 DP-5 참조.

#### S4. 동시 발화

```mermaid
sequenceDiagram
  participant S as Stabilizer
  participant P as Pipeline (matcher)
  participant U as UI
  Note over S: A, B 모두 ≥0.4 가 3프레임 연속
  S->>P: active = [A, B]
  P->>U: active:[A, B] → 테두리 둘 다
  Note over P: 자막 [t1,t2] 도착
  P->>P: 트랙별 교집합 계산<br/>A·B 교집합이 1프레임이라도 겹침 → None
  P->>U: captions:[{text, color: None}]
  U->>U: 설계: 중립색 패널
  Note over U: 현재 코드: 화면에 색 있는 사람이 1명뿐이면<br/>그 색을 붙임 (보정 b, 미준수)
```

**그림 3.** S4 동시 발화. 테두리는 각자 판정, 자막은 겹침이 있으면 무색.

| 구분 | 테두리 | 자막 |
|---|---|---|
| 제안서 목표 (7.2) | 임계값 넘는 사람만 표시 | 겹친 구간 자막은 화자 색 없이 |
| 설계 기준 (이 문서) | 동일 | 동일. `DisplayCaption.color = None` 이면 UI 는 중립색으로 그린다 |
| 현재 코드 | 구현됨 — 각자 조건 만족 시 둘 다 표시 (`stabilizer.py`) | 파이프라인은 구현됨 — `matcher.py` 가 1프레임이라도 겹치면 `None`, `test_pipeline.py` 테스트 있음³. **UI 보정 (b) 가 이를 되돌릴 수 있음(현재 미준수)** |
| 1차 멘토링 보고서 | "일단 미표시" | "자막 무색 처리 검증 중"³ |

#### S6. 얼굴 추적 ID 끊김 / 재등장

```mermaid
sequenceDiagram
  participant F as InspireFace
  participant A as 어댑터
  participant P as Pipeline(색 배정)
  participant V as 성문 재식별(설계안)
  F->>F: 트랙 끊김 (가림·이탈)
  F->>F: 재등장 → 얼굴 임베딩으로 기존 face_id 매칭 시도
  alt 매칭 성공
    F->>A: 같은 id
    A->>P: 같은 track_id → 같은 색 유지
  else 매칭 실패
    F->>A: 새 id
    A->>P: 새 track_id → 다음 색 배정 (6색 소진 후 무색)
    Note over V: 설계안: 발화 ≥0.5초 시 WeSpeaker 임베딩 →<br/>기존 voice_profile 코사인 유사도 ≥ 임계 → "같은 사람" 신호
    V-->>P: 색 승계 (미구현)
  end
```

**그림 4.** S6 추적 ID 끊김. 현재는 InspireFace 임베딩 재식별만 있고, 목소리 지문 재식별은 설계안.

| 구분 | 내용 |
|---|---|
| 현재 동작 | `track_id = int(FaceProfile.id)` = 얼굴 임베딩으로 재식별된 id. 패키지가 트랙 끊김 시 기존 id 를 돌려주려 시도(`inspireface_detector.py` 166~199행, 임계값 [미확인]). 실패하면 새 id → `core._colors` 에 새 색. 9/13 라이브 12분 세션에서 2~3명에게 큰 트랙 6개가 붙음(findings §G-2) → 재식별이 완전하지 않음¹ |
| 현재 코드의 가림 | UI 보정 (a) 가 **자막 색이 남아 있는 동안** 옛 id 의 테두리를 유지해 색 변화를 가림(현재 미준수) |
| 목표 동작 (설계안) | 새 트랙이 기존 트랙의 목소리 프로필과 유사하면 같은 사람으로 보고 색을 승계. 패키지 내장 `voice_profiles` 코사인 유사도 사용, 패키지 기본 임계 0.65. 한국어 환경 임계값 미실측 |
| 결정 필요 | 적용 여부·형식 변경(SpeakerEvent 에 "같은 사람" 신호 필드 추가 = BREAKING) → §5.2 |

#### S3 · S5 · S7 요약 (전문은 내부 기준 문서)

| 시나리오 | 설계 기준 | 현재 코드 동작 | 확인 지점 |
|---|---|---|---|
| S3 저확신 → 무표시 | 점수 < `on_thr 0.4` 이면 아무도 켜지 않음(DP-1). 얼굴 폭 < 64px·VAD 발화 구간 밖·색 팔레트 초과 트랙은 판정 대상 제외 | 그대로 구현. 중간 점수(0.0~0.4)는 상태 유지, 연속 카운트만 초기화. 단 UI 보정 (b)가 무색 자막에 색을 붙일 수 있음(미준수) | §4.1 C7 |
| S5 침묵 → 소등 | 소등은 `off_thr 0.0` 미만 5프레임 연속 또는 마지막 이벤트 후 `stale_seconds 0.8` 경과. 자막은 수신 후 5초 뒤 제거 | 그대로 구현. VAD 가 500ms 무음이면 TURN_END → 이벤트 중단 → 0.8초 뒤 트랙 삭제. 단 보정 (a)로 자막이 남은 5초간 소등이 화면에 늦게 반영될 수 있음(미준수) | §4.1 C7 |
| S7 STT 5분 제한 → 재연결 | 270초마다 스트림 교체, 자막 시간축은 오프셋 누적으로 연속. 비정상 종료 시 1초 간격 3회 재시도 후 STT 만 중단, 테두리 경로는 유지 | 그대로 구현 (`stt.reconnect_seconds 270`, `reconnect_attempts 3`). 교체 순간 문장은 둘로 나뉠 수 있음(허용). 실서버 270초 교체 10/8 확인(310초 전송, 자막 125개, 역행 없음) | §4.1 C8 |

### 2.4 상태 전이 — 트랙별 표시 상태 머신

`src/pipeline/stabilizer.py` 의 `TrackState{end, bbox, active, high, low}` 기준. 트랙마다 하나씩 존재한다.

```mermaid
stateDiagram-v2
  [*] --> 미등록
  미등록 --> 관찰: 첫 SpeakerEvent 수신 (TrackState 생성, active=false)
  관찰 --> 관찰: score ≥ on_thr 0.4 → high+1, low=0 (high 3 미만)
  관찰 --> 표시: high ≥ on_frames 3 → active=true
  관찰 --> 관찰: score 0.0~0.4 → high=low=0
  표시 --> 표시: score ≥ 0.4 → high+1, low=0
  표시 --> 표시: score 0.0~0.4 → high=low=0 (active 유지)
  표시 --> 표시: score 미만 off_thr 0.0 → low+1, high=0 (low 5 미만)
  표시 --> 관찰: low ≥ off_frames 5 → active=false
  관찰 --> 미등록: now − end ≥ stale_seconds 0.8 (snapshot 이 삭제)
  표시 --> 미등록: now − end ≥ 0.8 (snapshot 이 삭제 = 소등)
  관찰 --> 관찰: start − end > max_gap 0.12 → 카운터 초기화
  표시 --> 관찰: start − end > max_gap 0.12 → 새 TrackState (active=false)
```

**그림 5.** 트랙 표시 상태 머신. `snapshot(now)` 는 `active ∧ end ≤ now ∧ 색 있음` 인 트랙만 `{track_id, bbox, color}` 로 반환한다(track_id 순 정렬).

이벤트 거부 규칙(상태 변화 없음): `end ≤ start`, `now − end ≥ 0.8`, bbox 비정상, 같은 트랙의 중복·역순·겹침(`end ≤ state.end` 또는 `start < state.end`).

---

## 3. 전체 서비스 구조 설계 (과제 항목 2)

### 3.1 개략 설계 (High-level)

#### 3.1.1 설계 원칙 (구현이 따라야 할 기준)

제안서 4.4절과 `CLAUDE.md` 의 원칙을 ID 로 고정한다. 코드가 원칙과 다른 곳은 "현재 미준수"로 적고 수정 대상으로 둔다.

| ID | 원칙 | 구현 위치 (준수) | 현재 미준수 (수정 예정) |
|---|---|---|---|
| DP-1 | **저확신이면 아무도 표시하지 않는다.** 점수 < `on_thr` 이면 `active` 는 빈 리스트. 자막도 화자가 확정되지 않으면 `color=None` | `stabilizer.py`, `matcher.py`(min_coverage, 동률 → None) | (i) UI 보정 (b): 무색 자막에 화면의 유일한 색을 붙임(`renderer.py` 186~200행). (ii) matcher 단독 후보 규칙: 후보가 1명이면 `min_coverage 0.6` 을 건너뛰고 색 부여(`matcher.py` 34~37행, 10/5)⁹ — 자막의 작은 일부만 겹쳐도 색이 붙음 |
| DP-2 | **깜빡이지 않는다.** 점등·소등은 N/M 프레임 연속 조건 | `stabilizer.py` 3/5 프레임 | — |
| DP-3 | **동시 발화 구간 자막은 `color=None`** | `matcher.py` | UI 보정 (b) 가 되돌릴 수 있음 |
| DP-4 | **테두리는 얼굴을 가리지 않는다** (NFR-07) | `neon_renderer.py` 마스크 외곽만, 내부 미채색 | — |
| DP-5 | **판정 로직은 파이프라인에만 둔다. UI 는 `DisplayState` 를 그대로 그린다.** 유지·보정·추측을 UI 에서 하지 않는다 | `ui/__init__.render(frame, state, faces)` 계약 | UI 보정 (a): 색 있는 자막이 보이는 동안 비활성 트랙 테두리를 `held` 로 계속 그림(`renderer.py` 203~228행)⁸. UI 가 `_track_colors` 를 별도로 기억 |
| DP-6 | **튜닝값은 `config.yaml` 한 곳.** 코드에 상수를 박지 않는다 | `config.yaml` 절별 담당 + 각 모듈의 검증 | 패키지 내부 상수(VAD 0.5/300/200/500ms, 성문 0.65/0.25, InspireFace 0.5, `MAX_TRACK_AGE 5.0`)는 환경변수 `LRASD_*` 로만 조정 — 외부 패키지라 config 밖. 부록 A 에 별도 표기 |

- 10/5 보정 (a)(b)는 "자막 색과 테두리가 어긋나 보이는" 증상을 UI 에서 막으려 한 것이다. 증상의 원인은 (1) 자막이 문장 단위로 늦게 도착(최대 3초)해 테두리가 이미 꺼진 뒤 자막이 뜨는 것, (2) 트랙 재식별 실패로 색이 바뀌는 것이다. 설계상 이 두 원인은 **파이프라인**(자막 보관 규칙, 재식별)에서 다루고 UI 는 그리기만 한다. 보정 (a)(b)·단독 후보 규칙을 되돌릴지, 파이프라인 규칙으로 옮길지는 §5.2 미결 사항.

#### 3.1.2 시스템 구성도

```mermaid
flowchart LR
  subgraph L1["입력 레이어"]
    CAM["카메라 1대<br/>cv2.VideoCapture"]
    MIC["마이크 1개<br/>PyAudio 16kHz"]
    FILE["영상 파일<br/>(ffmpeg 오디오 추출)"]
  end
  subgraph L2["처리 레이어"]
    ASDM["src/asd<br/>pipeline_adapter + asd_patches<br/>→ SpeakerEvent"]
    STTM["src/stt<br/>ClovaSTT<br/>→ CaptionEvent"]
    PIPE["src/pipeline<br/>Pipeline / Stabilizer / matcher<br/>→ DisplayState"]
  end
  subgraph L3["출력 레이어"]
    UIM["src/ui<br/>분할·네온·자막 패널<br/>→ 합성 프레임"]
    REC["recorder<br/>예측 CSV · fps · 자막 JSONL<br/>(파일 모드만)"]
    LOG["터미널 로그"]
  end
  subgraph EXT["외부 의존"]
    DT["DeepTalk-ASD 0.3.1<br/>InspireFace · Silero VAD · LR-ASD ONNX<br/>(WeSpeaker 내장, 미사용)"]
    CLOVA["클로바 Speech gRPC<br/>clovaspeech-gw.ncloud.com:50051"]
    PPH["PP-HumanSeg ONNX<br/>(OpenCV Zoo)"]
    CFG["config.yaml · .env"]
  end
  CAM --> ASDM
  FILE --> ASDM
  MIC --> ASDM
  MIC --> STTM
  FILE --> STTM
  ASDM --> PIPE
  STTM --> PIPE
  PIPE --> UIM
  PIPE --> REC
  PIPE --> LOG
  CAM --> UIM
  DT -.-> ASDM
  CLOVA -.-> STTM
  PPH -.-> UIM
  CFG -.-> ASDM
  CFG -.-> STTM
  CFG -.-> PIPE
  CFG -.-> UIM
```

**그림 6.** 시스템 구성도. 외부 형식(DeepTalk 반환값, 클로바 JSON)은 각 래퍼 안에 가두고, 모듈 사이에는 `SpeakerEvent` / `CaptionEvent` / `DisplayState` 만 흐른다.

#### 3.1.3 실행 형태 (프로세스·스레드·큐)

단일 프로세스 `scripts/run_pipeline.py`. 두 모드가 있다.

```mermaid
flowchart LR
  subgraph MAIN["메인 스레드"]
    CAP["cap.read()"] --> SUB["worker.submit_video()<br/>최신 1장 슬롯"]
    COL["collect(): outbox 소비 → client.poll()<br/>→ pipeline.step() → ui.render() → 로그"]
  end
  subgraph MICT["shared-microphone 스레드"]
    MR["mic.read(30ms)"] --> FAN["AudioFanout.feed()"]
  end
  subgraph ASDT["pipeline-asd 스레드 (ASDWorker)"]
    W["inbox 소비: 쌓인 오디오 전부 → 영상 1장<br/>→ adapter.audio()/video() → outbox"]
  end
  subgraph STTT["gRPC 송수신 스레드 (ClovaSTT)"]
    G["100ms 큐 → 스트림 → 응답 큐"]
  end
  FAN -->|"('audio', 샘플시각, pcm)"| INBOX[("inbox<br/>maxsize 160")]
  FAN -->|"같은 PCM"| G
  SUB -->|"프레임"| W
  INBOX --> W
  W --> OUTBOX[("outbox<br/>maxsize 10000")]
  OUTBOX --> COL
  G --> COL
```

**그림 7.** 웹캠 모드 실행 형태. 카메라와 마이크는 서로 다른 스레드가 읽고, ASD 추론은 전용 스레드에서, STT 는 gRPC 스레드에서 돈다. 메인 스레드는 결과를 모아 파이프라인·UI 를 돌린다.

| 항목 | 웹캠 모드 (`main()`) | 파일 모드 (`run_file()`) |
|---|---|---|
| 스레드 | 메인 + `shared-microphone` + `pipeline-asd` (+ STT gRPC 내부 스레드) | 단일 스레드, 순차 |
| 영상 전달 | `submit_video()` 가 최신 1장만 보관, 미처리 프레임은 대체되고 `건너뛴 영상` 카운트 증가 (10/1 실측 0) | 모든 프레임 처리, 드롭 없음 |
| 오디오 전달 | `inbox` (`live.input_queue_size 160` = 30ms×160 = 4.8초분). 가득 차면 `RuntimeError` 로 **음성을 버리지 않고 중단** | 프레임마다 `media_time` 까지의 오디오를 30ms 청크로 먼저 투입 |
| 처리 순서 | 작업자는 "쌓인 오디오 전부 소진 → 영상 1장" (10/5 `live.py` 70~75행) | 오디오 → 프레임 → `step` → `recorder.write_frame()` |
| 시간축 | `perf_counter() − origin` (세션 시작 기준 초). 오디오 시각 = 누적 샘플 수 / 16000 | 미디어 초 (`frame_idx / fps`, `audio_cursor / 32000`) |
| 기록 | CSV 14열(10/8 추가. timestamp = epoch 초, fps = 메인 루프 fps, 얼굴은 화면 갱신 시점의 최신 `last_faces`) · `{tag}_fps.txt` · `{tag}_captions.jsonl` | CSV 14열(미디어 초) · `{tag}_fps.txt` · `{tag}_captions.jsonl` |
| 종료 | stop → 마이크 join → `worker.request_finish()`(쌓인 영상 버리고 오디오만 소진 후 `adapter.finish()`) → `client.finish()` → 해제. `live.shutdown_seconds 20` | 끝까지 처리 후 flush. `--show` 에서 Q/Esc 면 마지막 flush 생략 |
| 결정성 | — | 같은 파일 2회 실행 시 CSV 동일 (9/25 확인) |

#### 3.1.4 모듈 책임 표

| # | 모듈 | 책임 | 코드 위치 | 담당 | 대응 FR/NFR |
|---|---|---|---|---|---|
| 1 | 영상 입력 | 카메라/파일 프레임 읽기, ASD 작업자에 전달 | `scripts/run_pipeline.py`, `src/pipeline/live.py` | 이은찬 | FR-01 |
| 2 | 얼굴 검출·추적 | 얼굴 bbox·추적 ID·머리 자세 | DeepTalk InspireFace (`pipeline_adapter.video`) | 김상민 | FR-03 |
| 3 | 음성 입력·VAD | 마이크 PCM 분배, 발화 구간 검출 | `live.AudioFanout`, Silero VAD (`pipeline_adapter.audio`) | 이은찬 / 김상민 | FR-02, FR-04 |
| 4 | ASD 점수 산출 | 트랙별 프레임 로짓 (리샘플·크롭 패치 포함) | `src/asd/asd_patches.py` | 김상민 | FR-05 |
| 5 | ASD 후처리 | 얼굴 크기·VAD 게이팅, 히스테리시스 | `pipeline_adapter._evaluate`, `src/pipeline/stabilizer.py` | 김상민 / 이은찬 | FR-07, FR-11, NFR-02 |
| 6 | 화자 임베딩 재식별 | 트랙 끊김 시 같은 사람 판정 (설계안) | 미구현 (패키지 `voiceprint.py` 보유) | 김상민 | FR-03, FR-06 |
| 7 | STT | 클로바 gRPC 스트리밍, 재연결 | `src/stt/client.py` | 이은찬 | FR-08 |
| 8 | 자막–화자 정합 | 자막 구간 ↔ 발화 이벤트 최다 겹침 | `src/pipeline/matcher.py`, `core.snapshot` | 이은찬 | FR-10, FR-12 |
| 9 | 표시 안정화 | 트랙별 3/5 프레임 상태 머신, 색 배정 | `src/pipeline/stabilizer.py`, `core.py` | 이은찬 | FR-06, FR-11 |
| 10 | 세그멘테이션·테두리 | PP-HumanSeg 분할, 네온 외곽선 | `src/ui/human_segmenter.py`, `mask_cache.py`, `neon_renderer.py`, `renderer.py` | 종주원 | FR-06, NFR-07 |
| 11 | 자막 패널 | 하단 중앙 패널, 한글 줄바꿈, 화자 색 | `src/ui/caption_renderer.py` | 종주원 | FR-09, FR-10 |
| 12 | 설정·로깅·기록 | `config.yaml` 검증, 터미널 로그, 예측 CSV·JSONL | 각 모듈 검증 함수, `src/pipeline/recorder.py` | 전원 | NFR-01~05 측정 기반 |
| 13 | 평가 | mAP·오경보율·지연 측정 | `scripts/eval/` (AVA 스크립트 구현, 실환경 `eval_session.py` 미구현) | 김상민 | NFR-01~05 |

### 3.2 상세 설계 (Low-level)

각 모듈을 **입력 / 출력 / 핵심 로직 / 설정 파라미터 / 실패 모드** 로 적는다. 파라미터 표의 "현재 값"은 `config.yaml`(2026-10-05) 기준.

#### 3.2.1~3.2.12 모듈별 요약

각 모듈의 입력·출력·설정·실패 동작. 핵심 처리 로직과 파라미터 조정 영향의 전문은 내부 기준 문서 §3.2 에 있다. 불안정 판정의 원인이 집중된 **ASD 후처리(3.2.5)만 아래에 전문**을 싣는다.

| # | 모듈 | 입력 → 출력 | 설정 (`config.yaml`) | 실패 시 동작 |
|---|---|---|---|---|
| 3.2.1 | 영상 입력 | 카메라(640×480 요청) / 영상 파일 → BGR 프레임 + 시각 | `live.camera_width/height`, `report_interval` | 카메라 안 열림·읽기 실패 → 종료. 파일에 오디오 없음 → 종료. ASD 느리면 최신 프레임만 유지(드롭 카운트) |
| 3.2.2 | 얼굴 검출·추적 (InspireFace) | RGB 프레임 → `FaceProfile[]` (재식별 id, bbox, head_pose) | 패키지 내부(검출 신뢰도 0.5). 어댑터 `asd.face_max_age 0.5`, `min_face_px 64` | 얼굴 0명 → 이벤트 없음·무표시. 재식별 실패 → 새 id → 색 변경(S6) |
| 3.2.3 | 음성 입력·VAD (Silero) | 마이크 30ms PCM → ASD 버퍼 + 발화 구간 + STT feed | `live.audio_chunk_ms 30`, `input_queue_size 160`. VAD 는 패키지 기본값(음성 확률 0.5, 무음 500ms) | 마이크 오버플로 → 경고 후 그 청크 건너뜀(10/8). 그 외 마이크 오류 → 전체 종료. 입력 큐 가득 → 중단(음성을 버리지 않음). STT 예외 → STT 만 끔 |
| 3.2.4 | ASD 점수 산출 (LR-ASD + 패치 3개) | 트랙별 112×112 프레임열 + MFCC → 프레임별 로짓 | `asd.eval_interval 0.3`, `eval_window 1.0`, `min_window 0.3` | 창 < 0.2초·프레임 < 3장 → 그 트랙 점수 없음. 모델 없음 → 시작 시 실패(`--check`) |
| **3.2.5** | **ASD 후처리** | SpeakerEvent → `active[]` | `asd.on_thr 0.4 / off_thr 0.0`, `display.on_frames 3 / off_frames 5 / max_gap 0.12 / stale 0.8` | **아래 전문** |
| 3.2.6 | 화자 임베딩 재식별 (WeSpeaker) — **설계안, 미구현** | 발화 ≥ 0.5초 PCM → 트랙 간 "같은 사람" 신호 | 패키지 기본 유사도 임계 0.65/0.25, 한국어 미실측 | 짧은 발화 → 얼굴 재식별에만 의존. 애매 구간 → 색 승계 안 함 |
| 3.2.7 | STT (클로바 gRPC) | PCM → `CaptionEvent` (문장 단위, 최대 3초 뒤 도착 — 설계상 허용, 10/9 결정) | `stt.gap_ms 800`, `segment_ms 3000`, `reconnect_seconds 270`, `queue_chunks 100` | 키 없음 → 조기 실패. 큐 10초 초과 → STT 만 중단. 3회 재연결 실패 → `[STT 중단]`, ASD 계속 |
| 3.2.8 | 자막–화자 정합 | CaptionEvent + 최근 30초 SpeakerEvent → track 또는 None | `pipeline.min_coverage 0.6`, `history_seconds 30`, `caption_seconds 5`, `max_captions 3` | 겹침 < 0.6·동률·두 트랙 겹침 → None(무색). 10/5 추가된 "단독 후보면 커버리지 무시" 규칙은 DP-1 충돌(미준수) |
| 3.2.9 | 표시 안정화·색 배정 | SpeakerEvent → 트랙 상태 머신(§2.4), 첫 등장 순 6색 | `pipeline.display.*`, `pipeline.colors` | 7번째 트랙부터 무색 → active 제외 |
| 3.2.10 | 세그멘테이션·테두리 (PP-HumanSeg) | 프레임 + `active` + 얼굴 목록 → 몸 윤곽 네온 | `ui.mask_fps 15`, `ui.max_people 6`, `ui.neon.*`, 모델 URL·SHA256 | 분할 예외 → bbox 실루엣 폴백. 폰트·모델 없음 → 초기화 실패. 10/5 UI 보정 (a)(b)는 DP-5 충돌(미준수) |
| 3.2.11 | 자막 패널 | `captions` → 하단 중앙 패널(최대 3개, 한글 글자 단위 줄바꿈) | `ui.caption.*`, `ui.status_caption` | 자막·활성 화자 모두 없음 → 패널 미표시 |
| 3.2.12 | 설정·로깅·기록 | config 검증, 터미널 로그, 파일 모드 예측 CSV 14열·fps·자막 JSONL | 전 절 | 웹캠·파일 모드 모두 기록(웹캠은 10/8 추가, epoch 시각). 평가는 파일 모드 |

#### 3.2.5 ASD 후처리 (가장 상세히 — 불안정 판정 원인의 72%)

**왜 중요한가.** 9/13 라이브 12분(17,921행) 분석(findings §G-2): 패키지 원래 판정(점수 > 0 이면 화자) 5,012건 중 **28%는 64px 미만 얼굴, 57%는 점수 < 0.4 의 약한 오탐** → 신뢰할 수 있는 판정은 28%뿐. 즉 모델이 아니라 후처리가 불안정의 원인(28 + 57 ≈ 72%가 후처리로 제거 가능). 설계상 후처리를 3단으로 둔다.

| 단 | 위치 | 규칙 | 제거 대상 |
|---|---|---|---|
| ① 얼굴 크기 필터 | `pipeline_adapter._evaluate` | 폭 < `asd.min_face_px 64` 트랙은 이벤트 미생성 | 작은 얼굴 오탐 (28%) |
| ② VAD 게이팅 | `pipeline_adapter._evaluate` | VAD 발화 구간과 겹치는 프레임만 이벤트 생성 | 무음 구간 오탐 |
| ③ 히스테리시스 | `src/pipeline/stabilizer.py` | on `asd.on_thr 0.4` × `display.on_frames 3` 연속 / off `asd.off_thr 0.0` × `display.off_frames 5` 연속 / `max_gap_seconds 0.12` / `stale_seconds 0.8` | 약한 점수 오탐 (57%), 깜빡임 |

| 항목 | 내용 |
|---|---|
| 입력 | `SpeakerEvent` (1/25초 단위, 0.3초마다 묶음) |
| 출력 | `stabilizer.snapshot(now)` → `ActiveSpeaker[] {track_id, bbox(마지막 이벤트), color}` (track_id 순) |
| 핵심 로직 | §2.4 상태 머신. 의사코드: `push(ev)`: 거부 조건 검사 → `start − state.end > 0.12` 면 새 TrackState → `s ≥ 0.4`: high += 1, low = 0, `high ≥ 3` 이면 active = True / `s < 0.0`: low += 1, high = 0, `low ≥ 5` 이면 active = False / 그 외: high = low = 0. `snapshot(now)`: `now − end ≥ 0.8` 트랙 삭제 → `active ∧ end ≤ now ∧ color` 인 트랙 반환 |
| 임계값 근거 | AVA 프레임 점수 F1 (findings §M.4): thr 0.0 → .752 / 0.2 → .773 / **0.4 → .775** / 0.6 → .764. SPEAKING 중앙값 +1.47, NOT 중앙값 −0.5 → on 0.4 / off 0.0 |

**설정 파라미터와 조정 시 영향**

| 키 | 현재 값 | 의미 | 올리면 | 내리면 |
|---|---|---|---|---|
| `asd.on_thr` | 0.4 | 점등 점수 문턱 (matcher 의 `score_threshold` 와 공유) | 오경보↓, 미검출·점등 지연↑ | 반대 |
| `asd.off_thr` | 0.0 | 소등 점수 문턱 (≤ on_thr 강제) | 소등 빨라짐, 깜빡임↑ | 소등 느려짐 |
| `pipeline.display.on_frames` | 3 | 점등에 필요한 연속 프레임 수 | 점등 지연 +40ms/프레임, 오경보↓ | 반대 |
| `pipeline.display.off_frames` | 5 | 소등에 필요한 연속 프레임 수 | 소등 지연↑, 화자 전환 겹침↑ | 깜빡임↑ |
| `pipeline.display.max_gap_seconds` | 0.12 | 이보다 긴 공백이면 카운터 초기화 (0 < gap ≤ stale 강제) | 프레임 누락(VAD 게이팅·리샘플 누락)을 건너뛰고 연속으로 봄 → 점등 쉬움 | 작은 누락에도 카운터 초기화 → 점등 어려움 |
| `pipeline.display.stale_seconds` | 0.8 | 마지막 이벤트 후 이 시간 지나면 트랙 삭제(소등) | 소등 지연↑, 침묵 후 잔상↑ | 틱 지연만으로도 소등될 위험 |
| `asd.min_face_px` | 64 | 판정 대상 최소 얼굴 폭 | 원거리 얼굴 제외↑ | 원거리 얼굴 포함되나 오탐↑ |
| `asd.face_max_age` | 0.5 | 박스 최신성 한계 | 사라진 얼굴에 잔상↑ | 추적 끊김 시 이벤트 끊김↑ |
| `asd.eval_interval` | 0.3 | 틱 주기 | 반응↓, CPU↓ | 반응↑, CPU↑ (0.2초면 1.4배) |

- `run_asd.py` 의 `SlidingJudge`(최근 0.5초 평균, silence_clear, 위치 기반 hold 0.8초)는 **제품 경로에 없다**. 제품 경로는 스태빌라이저(프레임 연속 카운트)로 대체. 두 방식의 AP 비교 미실시 → AP 0.72 는 `run_asd.py` 경로 값이며 제품 경로 AP 는 미측정⁴.
- 실패 모드: 틱이 늦어져(CPU 과부하) 이벤트의 `t_end` 가 `now` 보다 0.8초 이상 뒤처지면 이벤트가 stale 로 거부되어 점등이 안 되거나 소등됨 → `[진행]` 로그의 처리 fps 와 `건너뛴 영상` 으로 관측. VAD 게이팅으로 프레임이 0.12초 넘게 비면 카운터 초기화.

### 3.3 데이터 설계

#### 3.3.1 모듈 간 데이터 구조 (`src/pipeline/events.py` 그대로)

```python
class SpeakerEvent(TypedDict):      # ASD → 파이프라인
    t_start: float; t_end: float    # 초, 세션 시작 기준. t_end = t_start + 1/25
    track_id: int                   # int(FaceProfile.id), 재식별된 face_id
    score: float                    # LR-ASD 원시 로짓 (확률 아님)
    bbox: tuple[float, float, float, float]   # (x, y, w, h) px, 입력 프레임 좌표

class CaptionEvent(TypedDict):      # STT → 파이프라인
    t_start: float; t_end: float; text: str

class ActiveSpeaker(TypedDict):     # 파이프라인 → UI
    track_id: int; bbox: tuple[float, float, float, float]; color: str   # '#RRGGBB'

class DisplayCaption(TypedDict):
    text: str; color: str | None    # None = 화자 미확정 / 동시 발화

class DisplayState(TypedDict):
    active: list[ActiveSpeaker]; captions: list[DisplayCaption]
```

| 구조 | 생산자 → 소비자 | 유효성 (코드) |
|---|---|---|
| `SpeakerEvent` | `pipeline_adapter` → `Pipeline.push_speaker` | `validate_interval`: t_start ≥ 0, t_end ≥ t_start, 유한. track_id ≥ 0 int, score 유한 |
| `CaptionEvent` | `ClovaSTT.poll` → `Pipeline.push_caption` | t_end ≤ received_at (아니면 `ValueError`) |
| `DisplayState` | `Pipeline.snapshot` → `ui.render`, `recorder` | — |
| 내부: `TrackState{end, bbox, active, high, low}` | `stabilizer` | §2.4 |
| 내부: `video_buffer[track] = [(112×112 gray, t), …]`, `boxes[id] = (bbox, t)`, `speech[(t, t_end)]`, `last_faces[{track_id, bbox, head_pose}]` | 어댑터 | — |
| 내부: `_colors{track_id: color}`, history(SpeakerEvent 30초), captions(5초) | `core.Pipeline` | — |

이 세 형식의 필드를 바꾸면 README 해당 절을 같이 고치고 커밋 메시지에 `BREAKING:` 을 붙인다(`CLAUDE.md`).

#### 3.3.2 시간 기준

| 스트림 | 웹캠 모드 | 파일 모드 |
|---|---|---|
| 영상 프레임 | `perf_counter() − origin` (읽은 시각) | `frame_idx / fps` |
| 오디오 | `AudioFanout.samples / 16000` (누적 샘플 수) | `audio_cursor / 32000` (바이트 → 초) |
| STT 자막 | 스트림 첫 feed 기준 초 + `time_offset`(0) + 재연결 누적 오프셋 | 동일 |
| DeepTalk 내부 | 어댑터가 `origin + t` 로 변환해 넘김 (패키지는 perf_counter 가정) | `origin = 0.0` |
| `pipeline.step(now)` | `perf_counter() − origin` | `media_time` |

- 정합 기준은 **세션 시작 기준 초(float)** 하나다. 영상은 읽은 시각, 오디오는 샘플 수로 환산한 시각이므로 웹캠 모드에서 둘 사이 드리프트는 [확인 필요: 장시간 실행 시 영상·오디오 시계 차이 실측].
- STT 자막 시각은 클로바 응답의 ms 타임스탬프를 스트림 시작 기준으로 환산한 것이라, 마이크 → 서버 → 응답 경로의 지연은 `t_start/t_end` 에 포함되지 않는다(자막 **구간**은 실제 발화 구간을 가리킨다). 정합이 history 30초 안에서 사후에 이뤄지는 이유.

#### 3.3.3 색 할당 규칙

| 구분 | 규칙 |
|---|---|
| 현재 (`core.py` 49~52행) | track 첫 등장 순서로 `pipeline.colors` 6색(`#3BE8B0 #FFB347 #67B7FF #EF85FF #FFF176 #FF7F91`)을 차례로 배정. **재할당 없음**(세션 내 고정). 7번째 트랙부터 색 없음 → `active` 제외, 자막 무색 |
| 현재 UI | `_track_colors` 에 본 색을 별도 기억 (10/5, DP-5 미준수) |
| 재식별(InspireFace) 성공 시 | 같은 face_id 이므로 같은 색 |
| WeSpeaker 연동 시 (설계안) | 새 트랙이 기존 트랙과 "같은 사람"으로 판정되면 기존 색 승계, 새 색 소비 안 함. 승계 전까지는 DP-1 에 따라 무색/비활성 |
| 결정 필요 | 6색 소진 시(트랙 끊김 누적) 색 재활용 여부 — 현재는 영구 소진 → §5.2 |

#### 3.3.4 저장 포맷

예측 CSV 14열(`timestamp, frame_idx, track_id, bbox_x/y/w/h, is_speaking, confidence, fps, speaking_level, yaw, pitch, roll`), fps 요약, 자막 JSONL, 구간 단위 정답 라벨 CSV(`t_start,t_end,speaker,note`), 좌석 매핑 CSV 의 명세는 `docs/data_formats.md` 와 내부 기준 문서 부록 D 에 있다. `is_speaking` 은 안정화를 거친 **화면 상태**이고, `confidence` 는 원시 로짓이다.

### 3.4 화면 설계

#### 3.4.1 개략 — 레이아웃 와이어프레임

```
┌──────────────────────────────────────────────────────────────┐
│  영상 영역 (카메라 원본 640×480, 전체 창)                           │
│                                                              │
│   ╭──────╮      ╔══════╗      ╭──────╮                        │
│   │  A   │      ║  B   ║      │  C   │   ← 얼굴 bbox (그리지 않음)  │
│   ╰──────╯      ╚══════╝      ╰──────╯                        │
│  ╭────────╮   ╔══════════╗   ╭────────╮                       │
│  │        │   ║   활성    ║   │        │  ← 몸 윤곽. 활성 트랙만    │
│  │        │   ║  (B 색    ║   │        │     네온 외곽선, 내부 미채색 │
│  │        │   ║   네온)   ║   │        │                       │
│                                                              │
│              ┌──────────────────────────┐                     │
│              │ (오래된 자막, A 색 테두리)  │  ← 최근 3개 세로 적층    │
│              ├──────────────────────────┤     폭 ≤ 화면의 76%     │
│              │ (자막, 중립색 = 화자 미확정) │                       │
│              ├──────────────────────────┤                     │
│              │ 현재 문장 (B 색 테두리·글로우) │                     │
│              └──────────────────────────┘  ← 하단 여백 42px      │
└──────────────────────────────────────────────────────────────┘
  상태 표시: 별도 영역 없음. 자막이 없을 때만 패널 자리에 폴백 문구
  ("초록 테두리 발화자가 발화 중입니다." 등, ui.status_caption).
  진행·오류 상태는 터미널 로그.
```

**그림 8.** 화면 레이아웃. 영상 영역 위에 네온 윤곽, 하단 중앙에 자막 패널. 얼굴 박스는 그리지 않는다.

#### 3.4.2 상세

| 요소 | 설계 값 (`config.yaml ui`) | 비고 |
|---|---|---|
| 네온 윤곽 색 | 트랙 색 `pipeline.colors` 6색 | 초록·주황·파랑·보라·노랑·분홍 |
| 윤곽 두께·여백 | `outline_width 3`px, `outline_padding 8`px (마스크 바깥) | 얼굴 크기 170px 기준 0.60~1.45배 스케일 |
| 발광 | `glow_sigma 8.0`, `glow_alpha 0.78`, `line_alpha 1.0` | 마스크 내부 미채색 (NFR-07) |
| 윤곽 기준 | PP-HumanSeg 마스크 외곽 (15fps 갱신). 다른 사람과 맞닿은 경계선 제거. 마스크 실패 시 bbox 기반 실루엣(머리 타원 + 목 + 어깨) | |
| 자막 패널 크기 | 최대 폭 화면의 76%, 패딩 25/11px, 모서리 15px, 패널 간격 8px, 하단 여백 42px | 높이는 줄 수에 따라 |
| 자막 줄 수 | 최대 3개 패널(`pipeline.max_captions`). 패널당 줄 수 **제한 없음** — 글자 단위 줄바꿈 결과만큼(`_wrap_text`). 패널 폭은 화면의 38%~76%, 글꼴은 화면 폭/1080 비율로 0.65~1.5배 스케일 | 긴 문장(3초 분량)은 2~3줄이 보통. 줄 수 상한이 필요하면 설계 추가 대상 |
| 폰트 | 24px, AppleSDGothicNeo → … → DejaVu 순 탐색 | 한글 지원 폰트 필수 |
| 화자 색 적용 | 패널 테두리 3px + 글로우 9px 에 화자 색. 배경 (8,12,19) α 205 | 텍스트 색은 거의 흰색 (246,248,252) 고정, 화자 색은 테두리에만 |
| 저확신 (`active` 빈 리스트) | 윤곽 없음. 자막은 중립색 `#CDD4DE` | 설계 기준. 현재 코드는 보정 (b) 로 색이 붙을 수 있음 |
| 동시 발화 | 조건 만족 트랙 각각 윤곽. 겹친 자막은 중립색. 자막 없으면 폴백 "두 발화자가 동시에 발화 중입니다." | |
| 재연결 중 | 화면 표시 없음(테두리 정상). 터미널 로그만. 자막은 교체 후 이어서 도착 | 재연결 중 표시 여부 → §5.2 |
| 색 없는 트랙 (7번째~) | 윤곽 없음, 자막 무색 | |

### 3.5 외부 인터페이스

| 외부 | 사용 방식 | 입력 → 출력 · 주기 | 제약·처리 |
|---|---|---|---|
| 클로바 Speech gRPC | `clovaspeech-gw.ncloud.com:50051` `NestService/recognize` 양방향 스트리밍. `authorization: Bearer {Secret Key}`(.env) | CONFIG(`language ko`, semanticEpd gap 800ms / 최대 3000ms) → DATA(int16 PCM ≤ 1초, 100ms 큐) → `transcription{text, startTimestamp, endTimestamp}` → CaptionEvent | 연결 수명 5분 → 270초마다 epFlag flush 후 새 스트림, 오프셋 누적. 보낸 음성 시간 과금, `--no-stt` 로 차단 |
| DeepTalk-ASD 0.3.1 | `ASDDetectorFactory(inspireface, silero-vad, LR-ASD-ONNX).create()`. `append_video` / `append_audio` 사용, 발화 단위 `evaluate()` 는 미사용 | 프레임 → FaceProfile[] (매 프레임) · 30ms PCM → Utterance · ONNX 세션 직접 호출로 프레임별 로짓(0.3초) | 원본 수정 금지, 몽키패치 2곳: ① `append_video` 25fps 격자 리샘플(30fps 입력이 15fps 로 깎이던 결함) ② 학습 관례 크롭(입꼬리 중심 하반부 → bbox 1.4배 확장 중앙 112). 모델 46.7MB 자동 다운로드·SHA256 |
| PP-HumanSeg (OpenCV Zoo, Apache-2.0) | `cv2.dnn` CPU. `--show` 때만 로드, `~/.cache/glitter` 에 SHA256 검증 후 캐시 | 192×192 RGB → 사람/배경 점수 → 얼굴 중심 기준 사람별 마스크, 최대 15fps | 실패 시 bbox 실루엣 폴백 |
| WeSpeaker (패키지 내장) | 제품 경로 미사용, 재식별 설계안(3.2.6) | 16kHz PCM ≥ 0.5초 → 임베딩 | 중국어 학습 모델, 한국어 임계값 미실측 |
| ffmpeg | 파일 모드 시작 시 1회 | 영상 → 16kHz mono int16 PCM | 오디오 트랙 없으면 종료 |

### 3.6 제안서 대비 변경 사항

| 항목 | 제안서 (9/11) | 현재 (코드 `44647d1`) | 변경 이유 |
|---|---|---|---|
| 다인 환경 대응 (7.3) | 입력 해상도 상향 후 3·4·6인 검증 | **해상도 상향 폐기.** 얼굴 폭 64px 필터 + 촬영 시 카메라 거리로 확보 | AVA 실험에서 0.25×~2× 해상도 변화가 AP 노이즈 수준, 2× −0.005 (findings §I.4) |
| ASD 판정 단위 | 발화 단위 판정 (패키지 `evaluate()`) | **0.3초 틱 프레임 단위 판정 + 히스테리시스** (`evaluate_frames` + stabilizer) | `run_asd.py` 경로 AP 0.47 → 0.72. 제품 경로 AP 미측정⁴ |
| 시간 평활 | (언급 없음) | 사용 안 함 | 이동평균·중앙값 5/11/25 모두 AP ≤ 0 |
| 테두리 방식 | 얼굴 박스 테두리 발광 | **PP-HumanSeg 몸 윤곽 네온**, 얼굴 박스는 그리지 않음 | 얼굴을 가리지 않음(NFR-07), 시선이 얼굴에 머물도록 |
| 동시 발화 (7.2) | 임계값 넘는 사람만 표시 + 겹친 자막 무색 | 파이프라인은 동일하게 구현. 표시 정책은 "일단 미표시(무색)"로 두고 추후 조정. UI 보정 (b) 가 되돌릴 수 있어 수정 예정 | 9/22 결정. 전환 겹침 0.3초 규칙은 평가에만 |
| 화자 ID 유지 | 추적 ID 일관 유지 (FR-03) | InspireFace 얼굴 임베딩 재식별에 의존, 불완전. **목소리 지문 재식별 추가 검토(설계안)** | 9/13 라이브에서 2~3명에 트랙 6개 |
| 성문 융합 | DeepTalk 의 WeSpeaker 성문 사용 | 제품 경로에서 **미사용** | 프레임 단위 경로(`evaluate_frames`)가 성문 로직을 타지 않음 |
| 불안정 판정 원인 | 모델 성능 하락 (7.4) | **후처리** (작은 얼굴 28% + 약한 점수 57%) | findings §G-2 |
| 라이브 경로 결함 | — | 몽키패치 2개 (리샘플, 크롭) | 패키지 버그·학습 관례 불일치 |
| 임계값 위치 | — | `pipeline.display.on/off_threshold` 삭제 → `asd.on_thr 0.4 / off_thr 0.0` 을 stabilizer·matcher 가 공유 (9/24) | 튜닝값 단일화 (DP-6)⁵ |
| 기록 | — | 웹캠·파일 모드 모두 CSV·fps·자막 기록 (웹캠은 10/8 추가) | 평가는 라벨과 시간축이 맞는 촬영 영상 파일 모드로 |

### 3.7 검토된 대안 (교수·조교·멘토 제안)

| 제안 | 출처 | 결정 | 이유 (한 줄) |
|---|---|---|---|
| 노인 대상 검증 | 교수 | 검토 중 (진행 시 자막 크기·대비 조건 함께) | 긍정 수용, 세부 미정 → §5.2 |
| 자막을 화자 위치에 맞춰 표시 | 교수 | 미반영 | 인원 증가 시 자막이 흩어져 가독성 저하 (FR-09 "한 곳에 모음" 유지) |
| 목소리지문 오픈소스 | 교수 | 수용, WeSpeaker 연동 검증 중 (설계안) | 트랙 끊김 색 변경 문제의 대응 |
| 앱 형태 / PC 처리 → 핸드폰 출력 | 1차 멘토링 | 미반영 | 핸드폰 화면은 여럿이 함께 보기엔 자막이 작음 |
| speech separation | 1차 멘토링 | 미반영 | 오픈소스 대부분 GPU·비인과 모델 → CPU 실시간·500ms 목표와 충돌 |
| 크롬 확장(유튜브), 양방향 타이핑 자막 | 1차 멘토링 | 추후 검토 | 핵심 기능 이후 |
| 수화 인식 | 1차 멘토링 | 미반영 | 범위 밖 |
| 회의 기록·요약(클로바) | 1차 멘토링 | 핵심 기능 완료 후 추가 | 시점 → §5.2 |

---

## 4. 체크포인트 설계

### 4.1 단계별 체크포인트

파이프라인 각 단계에서 "정상이면 이렇게 보여야 한다"를 정의한다. "현재" 열은 2026-10-07 기준 확인 상태.

| # | 단계 | 확인 대상 | 정상 기준 | 확인 방법 | 담당 | 현재 |
|---|---|---|---|---|---|---|
| C1 | 설치·모델 | 의존성, ONNX 모델, 설정, 키 | `--check --no-stt` 가 "ASD 모델 / 파이프라인 설정 확인 완료"(10/8 부터 문구 변경. `--check` 는 `--source`·`--show` 와 같이 줘도 장치·API·화면을 열지 않음) 출력. `~/.cache/deeptalk_asd` 에 onnx 5개 + Pikachu | `python scripts/run_pipeline.py --check --no-stt [--show]` | 전원 | 확인됨 |
| C2 | 단위 테스트 | 모듈 계약 | **71개** OK⁶ | `python -m unittest discover -s tests -p 'test_*.py'` | 전원 | 확인됨 |
| C3 | 카메라·마이크 | 입력 루프 | `[진행]` 로그 1초마다, 처리 영상 ≈ 30/초, 건너뛴 영상 0, 음성 초가 경과 시간과 ±0.3초 | 웹캠 20초 실행 | 이은찬 | 10/1 실측: 578프레임/19.5초, 드롭 0 (화자 없는 상태) |
| C4 | 얼굴 검출·추적 | 트랙 수·안정성 | N명 착석 시 `[화자 감지] track_id` 가 **N개만** 등장. 파일 모드 예측 CSV 의 track_id 종류 수 = N. 10초 이상 ID 변동 0 | 터미널 로그 집계, CSV `track_id` 고유값 | 김상민 | 9/13 라이브 2~3명에 트랙 6개(미달 이력) → 10/8 실제 영상 30초: 3인에 트랙 정확히 3개(각 693행, 좌·중·우 분리). 30초 밖 재식별·3인 웹캠 재측정 필요 |
| C5 | 패치 적용 | 리샘플·크롭 | `asd_patches.apply()` 반환 `['resample(25fps grid)', 'crop(talknet cs=0.4)']`. 25fps/30fps 입력 모두 실효 25fps (findings §K.1) | 어댑터 생성 시 로그 [미확인: 어댑터가 반환값을 출력하지 않음] → 로그 출력 추가 권장 | 김상민 | 로그 없음 |
| C6 | ASD 점수 | 모델·패치 품질 | AVA val 1편 5분, `run_asd.py` 경로 AP ≥ 0.72 유지 (현재 0.717) | `eval_live_csv_map.py` + third_party 스크립트 (재현 명령 findings §I.5, §K.2) | 김상민 | 확인됨 (`run_asd.py` 경로) |
| C7 | ASD 후처리 | 게이팅·히스테리시스 | 점수 0.4 미만만 있는 사람은 `is_speaking` 0. 켜짐→꺼짐 전환이 1프레임 단위로 토글하지 않음(런 길이 ≥ 3/5 프레임). 얼굴 폭 < 64px 트랙은 이벤트 없음 | 파일 모드 예측 CSV 에서 트랙별 `is_speaking` 런 길이 분석. `test_stabilizer.py` 11개 | 김상민/이은찬 | 단위 테스트만. 실환경 CSV 분석 미실시 |
| C8 | STT 수신 | 자막 도착·연속성 | `[자막 수신] {"t_start","t_end","text"}`. 270초 근처에서 끊기지 않고 이어짐 (오프셋 연속) | `run_stt.py --duration 330` | 이은찬 | 10/8 확인됨: 반복 음성 310초 전송, 270초 자동 교체, 자막 125개(교체 후 16개), 시각 역행 없음 (`docs/demo_verification_2026-10-08.md`) |
| C9 | 자막–화자 정합 | matcher | 가짜 데이터 데모: 0~2초 A 발화 자막 → A 색, 4~6초 겹침 자막 → `null`, 13초 → 자막 없음 | `python scripts/run_pipeline_demo.py` (출력 고정) | 이은찬 | 확인됨 |
| C10 | UI | 렌더 | `--show` 창에 활성 화자 윤곽 + 하단 자막 패널. 3인 렌더 p95 ≤ 17ms. 얼굴 내부 미채색 | 합성 프레임 측정, `test_ui_neon.py` | 종주원 | 9/29 측정 11.2ms/p95 16.7ms |
| C11 | UI 가 판정을 그대로 그림 (DP-5) | 보정 로직 부재 | `active` 에 없는 트랙은 그리지 않고, `color=None` 자막은 중립색 | `test_ui_renderer.py` 에 역방향 테스트 추가 필요 | 종주원 | **미달** (보정 a·b 존재, §5.2 결정 후) |
| C12 | 기록 | CSV 결정성 | 파일 모드 CSV 헤더 14열 정확히 일치. 같은 파일 2회 실행 CSV 동일 | `diff` | 이은찬 | 9/25 확인 |
| C13 | 통합 (웹캠) | 엔드투엔드 | 3인 착석, 순서대로 발언 시 말하는 사람만 윤곽 점등·소등, 자막은 그 사람 색 | 웹캠 `--show` 60초, 화면 녹화로 검토 | 전원 | 6주차 3인 실환경 검증 예정 |

### 4.2 디버그 가이드 — 증상별 의심 단계와 확인 순서

| 증상 | 의심 순서 | 각 단계에서 보는 것 |
|---|---|---|
| 테두리가 엉뚱한 사람에 뜸 | ① 예측 CSV `confidence`(점수) → ② 임계값·히스테리시스 → ③ 입 크롭·리샘플 패치 → ④ 얼굴 크기 → ⑤ VAD 게이팅 | ① 그 트랙의 점수가 실제 ≥ 0.4 인지(모델 오탐) ② `asd.on_thr`, `display.on_frames` 가 config 값대로 적용됐는지(C7) ③ C5 패치 적용 여부, 크롭 이미지 확인 ④ `bbox_w` < 64 인 행이 `is_speaking=1` 이면 필터 결함 ⑤ 무음 구간에 이벤트가 있으면 VAD 상태 처리 결함 |
| 테두리가 아무에게도 안 뜸 | ① `[진행]` 처리 fps·건너뛴 영상 → ② `[화자 감지]` 로그 → ③ 얼굴 폭 → ④ VAD → ⑤ 점수 → ⑥ 색 팔레트 | ① 처리가 느리면 stale 거부(0.8초) ② 트랙 자체가 없으면 검출 문제(조명·거리) ③ 64px 미만이면 카메라 거리 ④ 마이크 입력 레벨(`abs_amplitude_threshold 0.01`) ⑤ 점수가 0.0~0.4 에 머물면 임계값 ⑥ 7번째 이후 트랙은 무색 → 트랙 폭증(C4) |
| 색이 바뀜 | ① `[화자 감지]` 로그에 새 track_id → ② InspireFace 재식별 → ③ 성문 재식별(설계안) | ① 같은 사람에게 2개 이상 id 가 찍히면 재식별 실패 ② 가림·측면·조명 조건 ③ 미구현 → §5.2 |
| 자막 화자 색이 틀림 | ① `SpeakerEvent`·`CaptionEvent` 시간축 → ② 겹침 매칭 → ③ 단독 후보 규칙 → ④ UI 보정 (b) | ① `[자막 수신]` 의 t_start/t_end 가 `[매칭]` 의 발화 구간과 같은 시계인지(§3.3.2) ② `min_coverage 0.6`, 동률 ③ 후보 1명이면 커버리지 무시(현재 코드) ④ UI 가 무색 자막에 색을 붙였는지 |

증상 9개 전체(깜빡임, 자막 끊김, 무색 자막, 잔상, 버벅임, 실루엣 폴백)는 내부 기준 문서 §4.2.

### 4.3 중간 데모(10/30) 기준

**보여줄 것**: 3인 착석, 참가자가 순서대로 발언 → 말하는 사람의 몸 윤곽만 점등·소등 → 문장이 끝나면 그 사람 색 자막이 하단에 쌓임. (제안서 평가 계획 "참가자 순서대로 발언 시 테두리 + 자막 통합 시연")

| 데모 순서 | 화면 기대 | 충족해야 할 체크포인트 | 현재 |
|---|---|---|---|
| 0. 시작 | 창 뜸, 아무 표시 없음 | C1, C3 | 충족 |
| 1. A 발언 | A 윤곽 점등 (0.5초 이내 체감), A 색 자막 | C4, C7, C8, C9, C10 | C8 충족(10/8). 지연 실측 없음 → **미달** |
| 2. B 발언 | A 소등·B 점등, B 색 자막 적층 | C7, C11 | C11 미달(보정 a 로 A 가 남을 수 있음) |
| 3. C 발언 | 동일 | C4 (3명 트랙 유지) | C4 재측정 필요 → **미달** |
| 4. 침묵 | 전부 소등, 5초 후 자막 사라짐 | C7 | 단위 테스트만 |
| 5. (선택) A·B 동시 | 둘 다 점등, 자막 중립색 | C9, C11 | 파이프라인 충족, UI 미달 |
| 6. 5분 초과 (선택) | 자막 끊김 없이 계속 | C8 | STT 단독 310초 충족(10/8). 카메라·ASD·UI 동시 5분은 미확인 |

- 데모 전 필수: C4(3인 트랙 N개 유지), C8(실서버 자막·270초 교체), C11(DP-5 결정 반영), C13(통합 60초).
- 데모 환경 리스크: 6인이 아닌 3인으로 시연 → NFR-04 6인 30fps 는 데모 범위 밖, 13주차 측정.

### 4.4 측정 체크포인트 (NFR-01~05)

| NFR | 지표 정의 | 측정 스크립트 | 데이터 | 시기 | 현재 |
|---|---|---|---|---|---|
| NFR-01 mAP ≥ 90 | AVA 공식 스크립트 AP (프레임·얼굴 단위, 예측 CSV ↔ 정답 IoU 매칭). 실환경은 구간 라벨 → AVA 형식 변환 후 동일 계산 | `scripts/eval/eval_live_csv_map.py` + `third_party/get_ava_active_speaker_performance.py` (구현). 라벨 변환기·`eval_session.py` (**미구현**, 김상민, 촬영 전 목표) | AVA val 1편 (현재) / 7주차 촬영 3·4·6인 각 3분 | 13주차 전체 | `run_asd.py` 경로 0.717. **`run_pipeline.py` 경로 미측정**⁴. 목표 90 대비 격차 큼 — 실환경(통제된 착석)에서 재평가 |
| NFR-02 오경보율 ≤ 10% | **화면 기준 프레임 비율**: 정답상 발화자가 아닌 트랙이 `is_speaking=1` 인 프레임 / 전체 프레임. 태그 행(laugh·cough·offscreen 등)은 무발화로 취급해 원인별 집계 | `eval_session.py` (미구현) | 7주차 촬영 영상 (파일 모드 CSV) | 13주차 | 미측정 |
| NFR-03 표시 지연 ≤ 500ms | 정답 발화 시작(라벨 `t_start`) → 그 트랙 `is_speaking` 이 처음 1 이 되는 프레임 시각. **p90** 보고 (`eval.latency_report p90`). 자막 지연은 측정 대상이 아님(설계상 허용) | `eval_session.py` (미구현) | 7주차 촬영 영상, 라벨 0.1초 정밀도 | **8주차 지연 실측**, 13주차 | 미측정. 이론 하한 0.32~0.62초² → 여유 적음 |
| NFR-04 30fps (6인) | `{tag}_fps.txt` 의 mean / p05. 웹캠은 `[진행]` 처리 fps | `recorder` (구현) | 6인 촬영 영상, 웹캠 6인 | 13주차 | 2인 183fps(ASD 단독), 웹캠 30fps(화자 없음). 6인 미측정, 산술 추정 CPU 80% |
| NFR-05 3→6인 하락 ≤ 5%p | 3인 vs 6인의 mAP·오경보율 차이 | 위와 동일 | 3·6인 촬영 영상 | 13주차 | 미측정 |

**표시 지연 하한 리스크 (NFR-03)**

- 구성 요소(코드·패키지 기본값 기준): VAD 발화 확정 `min_voice_duration_ms 200` + 평가 틱 대기 0~`eval_interval 0.3` + 점등 `on_frames 3` × 1/25초 = 0.12 → 합계 **0.32~0.62초** (ASD 추론·렌더·큐 지연 제외)². 1차 멘토링 보고서는 0.3~0.5초로 적었으나 `on_frames` 분을 더하면 상한이 0.5초를 넘을 수 있다.
- 실측 전 여유 확보 후보 (결정은 §5.2): `eval_interval` 0.3 → 0.2 (CPU 1.4배), `on_frames` 3 → 2 (오경보↑), VAD `min_voice` 단축(환경변수, 짧은 소리 오탐↑). 어느 것도 실측 없이 바꾸지 않는다.
- 측정 전제: 지연 실측은 라벨과 시간축을 맞출 수 있는 **촬영 영상 파일 모드**로 한다. 파일 모드는 드롭 없이 순차 처리이므로 실시간 큐·렌더 지연은 포함되지 않는다. 웹캠 모드도 10/8 부터 CSV 를 기록하지만 timestamp 가 epoch 초라 정답 라벨과 직접 맞추기 어렵고, ASD 가 분석한 프레임만 기록되는 것도 아니다 → 실시간 지연은 [확인 필요: 웹캠 CSV 와 화면 녹화를 함께 쓰는 측정 방법].

---

## 5. 구현 현황 및 미결 사항

### 5.1 모듈별 구현 상태 (커밋 `44647d1`, 2026-10-05)

- **완료**: 영상·음성 입력(웹캠/파일), 얼굴 검출·추적(패키지), ASD 점수 산출 + 패치 3개, ASD 후처리(필터·게이팅·히스테리시스), STT gRPC + 재연결(실서버 10/8 확인), 자막–화자 정합, 표시 안정화·색 배정, PP-HumanSeg 네온 테두리·자막 패널(`--show` 통합⁷), 설정·로깅·기록, AVA 평가 스크립트. 단위 테스트 71개⁶(전부 장치·서버 없는 가짜 입력). 10/8 실제 영상 30초 통합 리허설(자막 14개, 트랙 3개).
- **설계 원칙 미준수(수정 대상)**: UI 보정 (a)(b)⁸, matcher 단독 후보 규칙⁹.
- **미착수**: 화자 임베딩 재식별(설계안 3.2.6), 라벨 변환기·실환경 평가 `eval_session.py`(촬영 전 목표), 정답 라벨(8주차).
- **미측정**: 제품 경로(`run_pipeline.py`) AP⁴, 오경보율, 표시 지연 p90, 3인 이상 실환경 fps.

### 5.2 미결 설계 사항

결정 기한은 일정(§5.3)에 맞춘 **제안**이며 미팅에서 확정한다.

| # | 사항 | 선택지 | 영향 | 담당 | 기한(제안) |
|---|---|---|---|---|---|
| D1 | UI 보정 (a)(b) 처리 — DP-1·DP-5 충돌 | ⓐ 되돌림(UI 는 state 만 그림) ⓑ 파이프라인 규칙으로 이전(예: 자막 표시 중 해당 트랙 `active` 유지 규칙을 `core.snapshot` 에) ⓒ 유지하고 원칙 수정 | 데모 체감 vs 설계 일관성. C11. 10/8 합성 리허설에서 같은 증상 확인(자막 색 유지로 복수 테두리, 무색 자막 색 폴백). 윤곽이 옆 사람 어깨로 이어지는 분할 경계 문제도 발견. 자막 지연 허용 결정(§3.2.7)과 연동 — 보정 (a)의 원인이 자막 지연 | 종주원·이은찬 | 6주차(10/9) 미팅 |
| D2 | matcher 단독 후보 규칙 (min_coverage 우회) | 유지 / 폐기 / 완화된 커버리지(예: 별도 키) | 자막 색 정확도 vs 무색 자막 빈도 | 이은찬 | 6주차 |
| D3 | WeSpeaker 재식별 적용 여부·한국어 임계값 | 적용(형식 변경 BREAKING) / 보류(얼굴 재식별만) | FR-03·FR-06 색 안정성, 구현 공수, 7주차 영상으로 임계 측정 필요 | 김상민·이은찬 | 7주차(10/16) 촬영 후 |
| D4 | 표시 지연 여유 확보 방안 | `eval_interval` 0.2 / `on_frames` 2 / VAD min_voice 단축 / 현행 유지 후 실측 | NFR-03, CPU, 오경보 | 김상민 | 8주차 실측 후 |
| D5 | 동시 발화 표시 정책 | 현행(1프레임 겹침 → 무색) / `eval.overlap_min_s 0.3` 을 표시에도 적용 / 테두리는 점수 상위 1명만 | FR-12, 자막 무색 빈도 | 이은찬·김상민 | 12주차 전 |
| D6 | 6색 소진 후 색 재활용 | 영구 소진(현행) / 사라진 트랙 색 회수 | 긴 세션에서 무색 트랙 발생 | 이은찬 | 7주차 |
| D7 | 노인 대상 검증 여부 | 진행(자막 크기·대비 조건) / 보류 | 평가 계획·UI 파라미터 | 종주원 | [확인 필요] |
| D8 | 회의 요약 부가 기능 시점 | 핵심 완료 후(13주차 이후) / 범위 밖 | 일정 | 전원 | [확인 필요] |
| D9 | ONNX·OpenCV 스레드 과점유 | 스레드 수 제한 설정 추가 / 현행 | 버벅임(10/1 보고), 6인 CPU | 김상민 | 6인 실측 후 |
| D10 | 재연결 중·STT 중단 시 화면 표시 | 없음(현행) / 상태 문구 | 사용자 인지 | 종주원 | 9주차 전 |
| D11 | 실시간(웹캠) 지연 측정 방법 | 웹캠 CSV(10/8 추가, epoch 시각) + 화면 녹화 대조 / 파일 모드로 대체 | NFR-03 측정 타당성 | 이은찬 | 8주차 |

### 5.3 향후 일정과 체크포인트 매핑

| 주차 | 날짜 | 활동 | 통과해야 할 체크포인트 | 미결 결정 |
|---|---|---|---|---|
| 6 | 10/9 | 2차 멘토링·설계 보고서 제출. 3인 실환경 검증, 임계값 1차 튜닝 | C1~C3, C4(3인 트랙 N개), C13 | D1, D2 |
| 7 | 10/16 | 촬영 (3·4·6인 각 3분, 슬레이트·동시 발화 2회 이상 포함). 재식별 연동 착수 여부 | C5 로그 추가 | D3, D6 |
| 8 | 10/23 | 라벨링 (Audacity, 0.1초), 라벨 변환기·`eval_session.py`, 지연 실측 | C6(제품 경로 AP), C7 실환경 CSV, NFR-03 p90 | D4, D11 |
| 9 | 10/30 | 중간 데모 | §4.3 전부 (C4, C8, C11, C13 필수) | D10 |
| 10~11 | 11/6~13 | 오탐 분석·안정화, 정합·레이아웃, 3차 멘토링 보고서 | C7 재검, C11 | D8 |
| 12 | 11/20 | 동시 발화 로직·표시 | C9 확장 | D5 |
| 13 | 11/27 | 성능 측정 전체 (NFR-01~05), 결과 정리 | §4.4 전부 | D7, D8 |
| 14 | 12/4 | 최종 데모 | — | — |

---

## 부록

### A. `config.yaml` 전체 키 설명표 (2026-10-05 값)

| 절 | 키 | 값 | 의미 | 읽는 곳 |
|---|---|---|---|---|
| stt | `chunk_ms` | 100 | `run_stt.py` 전송 단위 | run_stt |
| stt | `queue_chunks` | 100 | 송신 큐·자막 큐 크기 (= 10초) | client.py |
| stt | `connect_timeout` | 10 | CONFIG Success 대기(초) | client.py |
| stt | `finish_timeout` | 15 | 마지막 자막 대기(초) | client.py |
| stt | `reconnect_seconds` | 270 | 스트림 교체 주기 (< 300 강제) | client.py |
| stt | `reconnect_attempts` | 3 | 비정상 종료 재시도 횟수 | client.py |
| stt | `reconnect_delay` | 1 | 재시도 간격(초) | client.py |
| stt | `language` | ko | 인식 언어 (ko/en/ja) | client.py |
| stt | `gap_ms` | 800 | EPD 무음 끊기 | client.py |
| stt | `segment_ms` | 3000 | EPD 최대 문장 길이 | client.py |
| asd | `model_dir` | ~/.cache/deeptalk_asd | 모델 캐시 | adapter |
| asd | `on_thr` | 0.4 | 점등 점수 문턱, matcher 점수 문턱 | stabilizer, matcher |
| asd | `off_thr` | 0.0 | 소등 점수 문턱 (≤ on_thr) | stabilizer |
| asd | `eval_interval` | 0.3 | 평가 틱 주기(초) | adapter |
| asd | `eval_window` | 1.0 | 평가 창 길이(초), ≥ eval_interval | adapter |
| asd | `eval_recent` | 0.5 | run_asd SlidingJudge 전용 | run_asd |
| asd | `min_window` | 0.3 | 첫 평가에 필요한 최소 누적(초) | adapter |
| asd | `face_max_age` | 0.5 | 박스 최신성 한계(초) | adapter |
| asd | `min_face_px` | 64 | 판정 대상 최소 얼굴 폭(px) | adapter |
| asd | `hold` | 0.8 | run_asd 전용 hold | run_asd |
| asd | `persist` | 0.5 | run_asd utterance 모드 | run_asd |
| asd | `speaking_threshold` | 0.4 | run_asd utterance 모드 | run_asd |
| live | `audio_chunk_ms` | 30 | 마이크 읽기 단위 (≤ 1000) | run_pipeline, live |
| live | `input_queue_size` | 160 | ASD inbox 크기 (오디오 4.8초분) | live |
| live | `output_queue_size` | 10000 | ASD outbox 크기 | live |
| live | `camera_width` / `camera_height` | 640 / 480 | 요청 해상도 | run_pipeline |
| live | `shutdown_seconds` | 20 | 종료 대기 | run_pipeline |
| live | `report_interval` | 1 | `[진행]` 로그 주기(초) | run_pipeline |
| pipeline | `min_coverage` | 0.6 | 자막 정합 최소 겹침 비율 (0~1) | matcher |
| pipeline | `history_seconds` | 30 | SpeakerEvent 보관(초) | core |
| pipeline | `max_history_events` | 10000 | 보관 상한 | core |
| pipeline | `caption_seconds` | 5 | 자막 표시 유지(초) | core |
| pipeline | `max_captions` | 3 | 동시 표시 자막 수 | core, caption_renderer |
| pipeline.display | `on_frames` | 3 | 점등 연속 프레임 | stabilizer |
| pipeline.display | `off_frames` | 5 | 소등 연속 프레임 | stabilizer |
| pipeline.display | `max_gap_seconds` | 0.12 | 카운터 초기화 공백 (0 < gap ≤ stale) | stabilizer |
| pipeline.display | `stale_seconds` | 0.8 | 트랙 만료(초) | stabilizer |
| pipeline | `colors` | `#3BE8B0 #FFB347 #67B7FF #EF85FF #FFF176 #FF7F91` | 6색 팔레트, 첫 등장 순 | core |
| ui | `status_caption` | true | 자막 없을 때 폴백 문구 | caption_renderer |
| ui | `max_people` | 6 | 마스크 분할 최대 인원 | renderer |
| ui | `mask_fps` | 15 | 분할 갱신 상한 | mask_cache |
| ui | `model_cache` | ~/.cache/glitter | PP-HumanSeg 캐시 | human_segmenter |
| ui | `model_url` / `model_sha256` / `model_timeout` | OpenCV Zoo raw / `552d8a98…df24` / 60 | 모델 다운로드·검증 | human_segmenter |
| ui.neon | `outline_padding` / `outline_width` / `glow_sigma` / `glow_alpha` / `line_alpha` | 8 / 3 / 8.0 / 0.78 / 1.0 | 네온 스타일 | neon_renderer |
| ui.caption | `font_size` / `max_width_ratio` / `padding_x` / `padding_y` / `gap` / `bottom_margin` / `radius` / `border_width` / `glow_radius` / `background_alpha` / `neutral_color` | 24 / 0.76 / 25 / 11 / 8 / 42 / 15 / 3 / 9 / 205 / `#CDD4DE` | 자막 패널 스타일 | caption_renderer |
| eval | `utterance_gap_s` | 0.5 | 라벨 구간 분리 기준 | 평가(미구현) |
| eval | `min_speech_s` | 0.3 | 최소 발화 길이 | 평가 |
| eval | `overlap_min_s` | 0.3 | 동시 발화 집계 기준 | 평가 |
| eval | `boundary_tolerance_s` | 0.2 | 경계 허용 | 평가 |
| eval | `latency_report` | p90 | 지연 보고 분위수 | 평가 |

**config 밖 상수 (패키지 내부, 환경변수 `LRASD_*` 로만 조정)**: VAD `vad_threshold 0.5` / `prefix_padding_ms 300` / `min_voice_duration_ms 200` / `silence_duration_ms 500` / `abs_amplitude_threshold 0.01`, `MAX_TRACK_AGE 5.0`, MFCC 25ms/10ms, 성문 임계 0.65/0.25, InspireFace 검출 신뢰도 0.5. 이 값들을 바꿀 일이 생기면 DP-6 에 따라 config 로 노출하는 패치를 검토한다.

### B · C · D. 레포 구조 · 실행 명령 · 저장 포맷·라벨링 규칙

내부 기준 문서 `docs/design/service-design.md` 부록 B(디렉터리 구조와 파일별 역할, 단위 테스트 구성), C(`run_pipeline.py` 옵션과 실행·테스트·평가 명령), D(예측 CSV 14열 명세, 라벨링 규칙 9항목과 절차) 참조. 라벨링 규칙 원문은 `docs/labeling_rules.md`, 저장 포맷은 `docs/data_formats.md`.

### 각주 — 1차 멘토링 보고서(9/25)와 다르게 적은 곳

1. **화자 ID.** 보고서는 "track_id 종속"으로 적었으나 코드의 `track_id` 는 InspireFace 가 얼굴 임베딩으로 재식별한 `FaceProfile.id` 다. 재식별은 있으나 불완전(9/13 라이브 2~3명에 트랙 6개). 목소리 지문 재식별은 미구현.
2. **표시 지연 하한.** 보고서 0.3~0.5초. 코드·패키지 기본값으로 계산하면 min_voice 0.2 + 틱 대기 0~0.3 + 3프레임 0.12 = 0.32~0.62초(추론·렌더 제외). 실측 없음.
3. **동시 발화 자막 무색.** 보고서 "검증 중" → 파이프라인 구현·테스트 완료(`matcher.py`, `test_pipeline.py`). 단 10/5 UI 보정 (b) 가 화면에서 되돌릴 수 있음.
4. **AP 0.47 → 0.72.** `run_asd.py` 경로(SlidingJudge) 값. 제품 경로(`run_pipeline.py`, stabilizer)의 AP 는 측정한 적 없음.
5. **점등·소등 임계값.** 보고서는 3/5 프레임만 언급. 코드는 `asd.on_thr 0.4 / off_thr 0.0` 을 stabilizer 가 공유하며, 9/24 에 `pipeline.display.on_threshold 0.5 / off 0.3` 이 삭제됨.
6. **단위 테스트 수.** 보고서 65개 → 코드 71개(13개 파일). 9/30~10/8 커밋으로 6개 추가(10/8 `test_pipeline_file_execution.py`).
7. **자막 패널.** 보고서 "6주차 통합 중" → `run_pipeline.py --show` 로 통합 완료(9/29 머지 `7d8afd8`).
8. **UI 유지 로직.** 9/29 리뷰 기준 "UI 에 유지 로직 없음" → 10/5 커밋 `44647d1` 에서 보정 (a)(b) 추가(PR 없이 main 직접 push). 본 문서는 설계 원칙 기준으로 "현재 미준수"로 분류.
9. **matcher 단독 후보 규칙.** 보고서 "최다 겹침 + min_coverage 0.6" → 10/5 에 후보 1명이면 min_coverage 미적용 추가.
