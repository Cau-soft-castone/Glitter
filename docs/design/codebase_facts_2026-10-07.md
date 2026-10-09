# Glitter 코드베이스 사실 정리 (설계 보고서 작성용)

- 작성: 2026-10-07 상민. 기준 커밋 `44647d1` (main, 2026-10-05). 코드를 직접 읽어 확인한 사실만 적었다.
- 용도: `design_report_prompt.md` 대로 설계 보고서(`docs/design/service-design.md`)를 쓰는 Claude 에게 코드 접근 없이도 정확한 수치·필드·동작을 주기 위한 자료. 보고서 목차 번호(§2, §3, §4, §5, 부록)에 맞춰 배치했다.
- 표기: 수치 뒤 괄호는 출처 파일. `[미확인]` 은 코드에서 확인하지 못한 것. `[보고서와 다름]` 은 1차 멘토링 보고서(9/25) 내용과 코드가 다른 곳.

---

## 0. 멘토링 보고서(9/25)와 코드가 다른 곳 — 먼저 읽을 것

| 항목 | 보고서 | 코드 현재 | 비고 |
|---|---|---|---|
| 단위 테스트 수 | 65개 | **71개** (13개 파일) | 9/30~10/8 커밋으로 6개 추가 |
| 테두리 점등·소등 임계 | 3프레임 on / 5프레임 off (임계값 언급 없음) | 프레임 수는 같음. 임계값은 `asd.on_thr 0.4` / `asd.off_thr 0.0` 을 stabilizer 가 공유 (`config.yaml`, `src/pipeline/core.py` 42~44행) | 9/24 커밋에서 `pipeline.display.on_threshold 0.5 / off 0.3` 이 삭제되고 asd 절로 통합 |
| 자막 패널 | "6주차 통합 중" | **통합 완료.** `run_pipeline.py --show` 로 파이프라인에 연결 (9/29 머지 `7d8afd8`) | |
| 동시 발화 자막 무색 | "검증 중" | **구현·테스트 완료.** `matcher.py` 가 겹침이 있으면 `None` 반환, `test_pipeline.py` 에 테스트 있음 | 테두리는 두 사람 각각 조건 만족 시 둘 다 표시(`stabilizer.py`), 이것도 구현됨 |
| UI 에 유지 로직 없음 (9/29 리뷰 기준) | — | **10/5 커밋 `44647d1` 에서 UI 가 다시 두 가지 보정을 함**: (a) 색 있는 자막이 화면에 남아 있는 동안 같은 색 track 의 테두리를 active 가 아니어도 계속 그림(`renderer.py` 203~228행 `held`), (b) 색 없는 자막이 있고 화면에 색 있는 사람이 1명뿐이면 그 색을 자막에 붙임(`renderer.py` 186~200행) | PR 없이 main 직접 push. 설계 원칙(파이프라인 판정 그대로 그림, 저확신 무표시)과 충돌. **보고서에서는 "현재 동작"으로 적되 미결 설계 사항으로 올릴 것** |
| matcher 겹침 비율 조건 | 자막 구간과 가장 많이 겹치는 화자, min_coverage 0.6 | 후보 화자가 **1명뿐이면 min_coverage 를 적용하지 않고** 그 화자 반환 (`matcher.py` 34~37행, 10/5 추가) | 같은 커밋 |
| 화자 ID | "track_id 종속" | 어댑터가 쓰는 ID 는 `FaceProfile.id` = InspireFace 검출기가 **얼굴 임베딩으로 재식별한 face_id** 이고, 원시 `track_id` 는 별도 필드. 패키지가 track 끊김 시 임베딩 매칭으로 같은 id 를 돌려주려 시도함 (`inspireface_detector.py` 166~199행) | 그래도 9/13 라이브 세션에서 2~3명에게 큰 트랙 6개가 붙음(findings §G-2) → 재식별이 완전하지 않다. 목소리 지문 재식별은 **미구현** |
| 목소리 지문(WeSpeaker) | "검토 중" | 패키지 안에 구현돼 있으나 **제품 경로에서는 사용 안 함.** 패키지 `evaluate()`(발화 단위) 안에서만 융합. 우리 경로의 `evaluate_frames()` 는 성문 미사용 (`asd_patches.py` 133행 주석) | |
| 예비 성능 | 2인 얼굴 검출 230fps, 전체 183fps | 같음(findings). 추가: 10/1 웹캠 20초 실측 — 처리 30fps, 건너뛴 프레임 0 (화자 없는 상태). 3인 640×480 UI 렌더 평균 11ms / p95 17ms (9/29 합성 프레임) | |
| 5분 재연결 | 자동 재연결 | 같음. 수치: `reconnect_seconds 270`, `reconnect_attempts 3`, `reconnect_delay 1` (`config.yaml stt`) | |
| 라이브 경로 AP | 0.47 → 0.72 | 같음 (findings §M.2, AVA val 1편 5분 구간, `run_asd.py` 경로). **`run_pipeline.py` 경로의 AP 는 아직 측정한 적 없음** | 자체 영상 없음 |

---

## 1. 레포 구조와 담당 (부록 B 용)

```
Glitter/
├── config.yaml                 # 모든 튜닝값 (절 = 담당자). 아래 §6 전문
├── requirements.txt            # deeptalk-asd==0.3.1, pyaudio==0.2.14, python-dotenv, requests,
│                               # grpcio==1.76.0, protobuf>=6.31.1, PyYAML==6.0.3, Pillow==12.3.0
├── .env.example                # CLOVA_STREAM_SECRET_KEY=, CLOVA_GRPC_URL=clovaspeech-gw.ncloud.com:50051
├── scripts/
│   ├── run_pipeline.py         # ★ 제품 경로 단일 진입점 (웹캠 / 영상 파일, --show UI, 기록)      — 은찬
│   ├── run_asd.py              # ASD 단독 실측 래퍼 (평가·비교용, 제품 경로 아님)                  — 상민
│   ├── run_stt.py              # STT 단독 실행 (마이크 / WAV)                                     — 은찬
│   ├── run_pipeline_demo.py    # 가짜 이벤트로 파이프라인 동작 확인 (장치·API 없음)                 — 은찬
│   ├── play_neon_preview.py    # 영상 + 예측 CSV + 자막 JSONL 재생기 (오디오 재생 포함)              — 주원
│   ├── run_live.command        # 더블클릭 실행 바로가기 (run_asd)
│   └── eval/
│       ├── eval_ava_map.py             # AVA 정답 박스 크롭 → 모델 상한 AP                         — 상민
│       ├── eval_live_csv_map.py        # 예측 CSV ↔ AVA 정답 IoU 매칭 → 실제 경로 AP                — 상민
│       └── third_party/get_ava_active_speaker_performance.py  # ActivityNet 공식 mAP (MIT, np.float 패치)
├── src/
│   ├── asd/                    — 상민
│   │   ├── asd_patches.py      # DeepTalk-ASD 몽키패치 3개 (리샘플 / 크롭 / 프레임별 점수)
│   │   └── pipeline_adapter.py # DeepTalk 결과 → SpeakerEvent 변환 (은찬 작성, 9/22부터 상민 관리)
│   ├── stt/                    — 은찬
│   │   ├── client.py           # ClovaSTT (gRPC 스트리밍, 재연결)
│   │   ├── nest.proto / nest_pb2.py
│   ├── pipeline/               — 은찬
│   │   ├── events.py           # SpeakerEvent / CaptionEvent / DisplayState TypedDict
│   │   ├── core.py             # Pipeline: step() / snapshot(), 색 배정, 자막 보관
│   │   ├── matcher.py          # match_speaker(): 자막–화자 최다 겹침
│   │   ├── stabilizer.py       # SpeakerStabilizer: 3/5 프레임 히스테리시스
│   │   ├── live.py             # AudioFanout(마이크 PCM 분배), ASDWorker(스레드)
│   │   └── recorder.py         # PipelineRecorder: 예측 CSV 14열 / fps / 자막 JSONL
│   └── ui/                     — 주원
│       ├── __init__.py         # initialize(config) / render(frame, state, faces)
│       ├── renderer.py         # UIRenderer: 분할·테두리·자막 합성 조정
│       ├── neon_renderer.py    # 네온 외곽선 (마스크 기반 / bbox 실루엣 폴백)
│       ├── human_segmenter.py  # PP-HumanSeg (OpenCV DNN), 모델 캐시(SHA256), 얼굴 중심 분할
│       ├── mask_cache.py       # 분할 마스크 15fps 캐시
│       ├── caption_renderer.py # Pillow 자막 패널 (한글 줄바꿈, LRU 캐시)
│       └── preview.py          # CSV/JSONL → DisplayState 재구성 (재생기용)
├── tests/                      # 71개, 전부 장치·네트워크·모델 없이 실행 (아래 §9)
├── data/labels/                # 정답 라벨 CSV 커밋 위치 (아직 비어 있음). data/ 의 나머지는 gitignore
└── docs/                       # findings.md(실험 기록), eval_scripts.md, data_formats.md, labeling_rules.md,
                                # meeting_2026-09-22.md, request_pipeline_2026-09-24.md, development_log.md, setup_notes.md, proposal.md
```

모듈 ↔ 요구사항 매핑(제안서 FR):
FR-01 영상 입력 → `run_pipeline.py` / FR-02 음성 입력 → `run_pipeline.py` + `live.AudioFanout` / FR-03 얼굴 검출·추적 → DeepTalk InspireFace (`pipeline_adapter.video`) / FR-04 발화 구간 → Silero VAD (`pipeline_adapter.audio`) / FR-05 화자 판정 → `asd_patches.evaluate_frames` / FR-06 테두리·색 → `stabilizer.py` + `core.py` 색 배정 + `ui/neon_renderer.py` / FR-07 임계값 미만 미표시 → `asd.on_thr` + stabilizer / FR-08 STT → `stt/client.py` / FR-09 자막 한 곳 → `ui/caption_renderer.py` 하단 중앙 / FR-10 자막 화자 색 → `matcher.py` + `core.snapshot` / FR-11 안정화 → `stabilizer.py` / FR-12 동시 발화 → `matcher.py`(무색) + `stabilizer.py`(둘 다 표시 가능).

---

## 2. 서비스 플로우 사실 (§2 용)

### 2.1 실행 명령과 모드 (`scripts/run_pipeline.py`)

| 옵션 | 기본 | 의미 |
|---|---|---|
| `--source` | `webcam` | `webcam` 또는 영상 파일 경로 |
| `--duration` | 웹캠 30초 / 파일 전체 | 웹캠: 실행 시간. 파일: 앞 N초만 |
| `--camera` | 0 | OpenCV 카메라 번호 |
| `--microphone` | 시스템 기본 | PyAudio 입력 장치 번호 |
| `--no-stt` | 끔 | CLOVA 호출 안 함 (요금 없음) |
| `--show` | 끔 | UI 창 표시. 이때만 PP-HumanSeg 모델 다운로드·로드 |
| `--tag` / `--outdir` | `session` / `scripts/results/` | 기록 파일 이름·위치 (파일 모드에서만 기록) |
| `--check` | 끔 | 모델·설정·키만 확인, 장치·API 미사용 |

- **웹캠 모드** (`main()` 182~361행): 스레드 3개. ① 메인 스레드 = 카메라 읽기 + `collect()`(이벤트 수집 → `pipeline.step()` → UI 렌더 → 로그) ② `shared-microphone` 스레드 = `mic.read(30ms)` → `AudioFanout.feed()` ③ `pipeline-asd` 스레드(`ASDWorker`) = inbox 소비 → 어댑터 → outbox. 큐: `inbox`(maxsize `live.input_queue_size` 160, 오디오 전용 + 영상은 별도 "최신 1장 슬롯"), `outbox`(maxsize 10000, SpeakerEvent). 시간축 = `time.perf_counter() - origin`(세션 시작 기준 초). 오디오 시각은 **샘플 수 / 16000** (`AudioFanout.feed`). 웹캠 모드도 10/8 커밋 `31e9369` 부터 CSV·fps·자막을 기록한다(timestamp = epoch 초, fps = 메인 루프 fps).
- **파일 모드** (`run_file()` 40~147행): 단일 스레드, 순차. ffmpeg 로 16kHz mono int16 PCM 전부 추출 → 프레임마다 `media_time = frame_idx / fps` 까지의 오디오를 30ms 청크로 먼저 어댑터에 넣고 → 프레임을 어댑터에 넣고 → `pipeline.step(media_time)` → `recorder.write_frame()`. 모든 프레임 처리(드롭 없음), 같은 파일 두 번 돌리면 CSV 동일(9/25 확인). 시간축 = 미디어 초. `--show` 에서 Q/Esc 로 끝내면 마지막 판정·자막 flush 를 건너뜀.
- 종료 순서(웹캠): stop → 마이크 스레드 join → `worker.request_finish()`(쌓인 영상 버리고 오디오만 소진 후 `adapter.finish()`) → `client.finish()`(마지막 자막) → 자원 해제. `shutdown_seconds 20`.
- 터미널 로그 종류: `[진행] t초 / 처리 영상 N / 건너뛴 영상 M / 음성 s초`(1초마다, `live.report_interval`), `[화자 감지] track_id=… color=…`(트랙 첫 등장), `[자막 수신] {…}`, `[매칭] {DisplayState}`(상태 바뀔 때만), `[STT 중단] …`, `[마이크 입력 실패] …`.

### 2.2 프레임 1장 / 음성 청크 1개의 경로

**영상 경로** (`pipeline_adapter.video(frame, t)`):
BGR 프레임 → RGB → `VideoFrame(RGB24)` → `ASD.append_video` (패치 2 적용 시 `_asd_append_video_crop`) → InspireFace 검출·추적(신뢰도 0.5) → `FaceProfile[]`(id, track_id, face_rectangle, head_pose, five_key_points, …) → 각 얼굴에 대해 `talknet_crop`(bbox 1.4배 확장 → 224 gray → 중앙 112) 을 `FaceData.asd_crop` 에 실어 `LRASDOnnxSpeakerDetector.append_video` (패치 1: 25fps 격자 리샘플) → 트랙별 `video_buffer[track] = [(112×112 gray, t), …]`. 어댑터는 `self.boxes[id] = (bbox, t)`, `self.last_faces = [{track_id, bbox, head_pose}]` 갱신 → `_evaluate()`.

**음성 경로** (`pipeline_adapter.audio(pcm, t)`): `AudioFrame(16kHz mono)` → `ASD.append_audio` → ① `speaker_detector.append_audio`(오디오 버퍼 적재) ② Silero VAD turn detector → `Utterance.turn_state`. 어댑터는 state 가 TURN_START/CONTINUE/CONFIRMED/SILENCE/END 면 `speech.append((t, t_end))` (발화 구간 게이팅용) → `_evaluate()`.

**합류 지점** (`pipeline_adapter._evaluate`, 65~94행):
`end = min(audio_end, video_end)`; 직전 평가 끝에서 `asd.eval_interval 0.3`초 이상 지났고 `end >= asd.min_window 0.3` 이면 → `asd_patches.evaluate_frames(detector, end - eval_window(1.0), end)` → 트랙별 (timeline 25fps, scores 로짓, valid) → 각 트랙에 대해 박스가 `face_max_age 0.5`초 안에 있고 폭 ≥ `min_face_px 64` 이면, 프레임 시각마다 **VAD 발화 구간과 겹치는 프레임만** `SpeakerEvent{t_start, t_end(=+1/25), track_id, score, bbox}` 생성. 즉 **SpeakerEvent 는 0.3초마다 묶음으로, 1/25초 단위 프레임별로 나온다.**

`evaluate_frames` 내부(`asd_patches.py` 126~169행): `_prepare_audio_features(start,end)` → MFCC(13차, 25ms 창 / 10ms 스트라이드) → 창 길이 < 0.2초면 `{}`; 트랙별로 창 안(±0.1초) 프레임 ≥ 3장이어야 포함; 오디오 임베딩 1회 + 트랙별 visual_frontend → av_backend 순차(배치는 5배 느려서 사용 안 함). 성문 미사용.

**STT 경로** (웹캠: `AudioFanout.feed` 가 같은 PCM 을 `ClovaSTT.feed` 에도 전달 / 파일: `run_file` 이 직접 feed): 100ms 큐 → gRPC 스트림 → CLOVA 응답 → `CaptionEvent{t_start, t_end, text}` (초, 스트림 시작 기준 + time_offset 0). `client.poll()` 로 메인 스레드가 수거.

**파이프라인** (`core.Pipeline.step(now, speakers, captions)`): `_advance(now)`(history 30초·captions 5초 만료) → `push_speaker`(색 배정: 처음 본 track 순서대로 `pipeline.colors` 6색, 초과는 색 없음 → active 에서 제외; `stabilizer.push`; history 적재) → `push_caption(received_at=now)`(t_end > now 면 ValueError) → `snapshot(now)`: captions 각각 `match_speaker(caption, history)` → track → 색; `active = stabilizer.snapshot(now)`.

**UI** (`ui.render(frame, state, faces)`): §4 참고.

### 2.3 시나리오별 실제 동작 (코드 기준)

- **S1 단일 화자 시작**: VAD 가 음성 확률 ≥ 0.5 를 보고 TURN_START (prefix_padding 300ms, min_voice 200ms — 패키지 기본값, `silero_vad_turn_detector.py` 35~39행) → 다음 0.3초 평가 틱에서 그 구간 프레임 점수 생성 → 점수 ≥ 0.4 인 프레임이 **같은 트랙에서 3개 연속**(`on_frames 3`, 프레임 사이 공백 ≤ `max_gap_seconds 0.12`) → `TrackState.active=True` → 다음 `snapshot` 에서 active 에 포함 → 테두리. 자막은 CLOVA 가 문장을 끊어(gap 800ms / segment 3000ms) 돌려줄 때 도착 → 그 구간과 가장 많이 겹친 트랙 색.
- **S2 화자 교체 A→B**: A 점수 < 0.0 프레임 5개 연속(`off_frames 5`) 또는 A 의 마지막 이벤트 끝에서 `stale_seconds 0.8` 경과 → A 소등. B 는 S1 과 동일. 둘 다 조건 만족하는 구간에선 둘 다 켜질 수 있음.
- **S3 저확신**: 점수가 0.0~0.4 사이(중간 구간)면 상태 유지하고 연속 카운트만 0으로 리셋(`stabilizer.py` 59~61행). 켜진 적 없으면 계속 꺼짐. 색 팔레트 초과 track 은 active 에서 제외(`stabilizer.snapshot` 의 `color_for(track) is not None` 조건). 얼굴 폭 < 64px 면 SpeakerEvent 자체가 안 나옴.
- **S4 동시 발화**: 테두리는 각자 조건 만족 시 둘 다 표시. 자막은 두 화자 구간이 **1프레임이라도 겹치면** `None`(무색) (`matcher.py` 28~31행; 9/22 결정 "일단 미표시", `eval.overlap_min_s 0.3` 은 평가 집계에만 씀). 단 10/5 UI 보정 (b) 때문에 화면에 색 있는 사람이 1명뿐이면 UI 가 그 색을 붙임 → 제안서 목표(겹친 자막 무색)와 현재 화면 동작이 다를 수 있음. **[보고서와 다름]**
- **S5 침묵**: VAD 가 500ms(`silence_duration_ms`) 무음이면 TURN_END → 이후 틱에서 발화 구간 밖 프레임은 이벤트 생성 안 됨 → 마지막 이벤트 끝 + 0.8초 뒤 stabilizer 가 track 제거(소등). 자막은 받은 시점부터 5초(`caption_seconds`) 뒤 사라짐.
- **S6 추적 ID 끊김**: InspireFace 가 임베딩으로 같은 face_id 를 되돌려 주면 색 유지. 실패해 새 id 가 나오면 `core._colors` 에 새 색이 배정(6색 소진 후엔 무색). 10/5 UI 보정 (a) 는 **자막 색이 남아 있는 동안** 옛 id 의 테두리를 유지해 가림. 목소리 지문 재식별은 미구현(설계안: 패키지 `voice_profiles` 코사인 유사도 0.65 이상 → 같은 사람. 한국어 임계값 미실측).
- **S7 STT 5분 제한**: `ClovaSTT.feed` 가 보낸 샘플 수가 270초분에 도달하면 그 청크에 교체 표식 → 송신 제너레이터가 epFlag=true 로 현재 스트림을 flush → 새 채널·스트림 → 세션 오프셋 += 보낸 샘플/16000 으로 시간 이어붙임. 교체 중 PCM 은 큐(100개×100ms = 10초)에 대기. 교체 순간 말하던 문장은 둘로 나뉠 수 있음. 비정상 종료 시 1초 간격 3회 재시도 후 `STTError` → 웹캠 모드는 `[STT 중단]` 출력 후 ASD 는 계속.

### 2.4 트랙 표시 상태 머신 (`stabilizer.py`)

상태: `TrackState{end, bbox, active(bool), high(int), low(int)}`, 트랙별. 입력: SpeakerEvent(score, t_start, t_end, bbox).
- 이벤트 거부: `end <= start`, `now - end >= stale_seconds(0.8)`, bbox 비정상, **같은 트랙의 중복·역순·겹침**(`end <= state.end or start < state.end`).
- `start - state.end > max_gap_seconds(0.12)` 면 카운터 초기화(새 TrackState).
- score ≥ on_thr(0.4): high += 1, low = 0; high ≥ on_frames(3) → active=True.
- score < off_thr(0.0): low += 1, high = 0; low ≥ off_frames(5) → active=False.
- 그 사이: high = low = 0, active 유지.
- `snapshot(now)`: `now - end >= 0.8` 인 트랙 삭제; `active and end <= now and color 있음` 인 트랙만 `{track_id, bbox(마지막 이벤트), color}` 로 반환, track_id 순 정렬.

---

## 3. 데이터 형식 (§3.3 용) — 코드 그대로

```python
# src/pipeline/events.py
class SpeakerEvent(TypedDict):
    t_start: float; t_end: float; track_id: int; score: float
    bbox: tuple[float, float, float, float]          # (x, y, w, h) px, 입력 프레임 좌표
class CaptionEvent(TypedDict):
    t_start: float; t_end: float; text: str
class ActiveSpeaker(TypedDict):
    track_id: int; bbox: tuple[float, float, float, float]; color: str      # '#RRGGBB'
class DisplayCaption(TypedDict):
    text: str; color: str | None                      # None = 화자 미확정/동시 발화
class DisplayState(TypedDict):
    active: list[ActiveSpeaker]; captions: list[DisplayCaption]
```
- 시간 단위 모두 **초(float), 세션 시작 기준**. score 는 **LR-ASD 원시 로짓**(양수=말함, AVA 실측 SPEAKING 중앙값 +1.47 / NOT −0.5), 확률 아님.
- 어댑터가 넣는 `track_id` = `int(FaceProfile.id)` (재식별된 face_id). bbox 는 float 튜플.
- 유효성: `core.validate_interval` — t_start ≥ 0, t_end ≥ t_start, 유한. `push_speaker`: track_id 는 0 이상 int, score 유한. `push_caption`: t_end ≤ received_at.

**시간 기준 변환 규칙**
| 스트림 | 웹캠 | 파일 |
|---|---|---|
| 영상 프레임 | `perf_counter() - origin` (읽은 시각) | `frame_idx / fps` |
| 오디오 | `AudioFanout.samples / 16000` (누적 샘플) | `audio_cursor / 32000` (바이트 → 초) |
| STT 자막 | 스트림 첫 feed 기준 초 + `time_offset`(0) + 재연결 누적 오프셋 | 동일 |
| DeepTalk 내부 | 어댑터가 `origin + t` 로 변환해 넘김 (패키지는 perf_counter 가정) | `origin = 0.0` |
| `pipeline.step(now)` | `perf_counter() - origin` | `media_time` |

**색 할당 규칙** (`core.py` 49~52행): track 첫 등장 순서로 `pipeline.colors` 의 다음 색. 재할당 없음(세션 내 고정). 7번째 track 부터 색 없음 → `color_for` None → active 제외, 자막도 무색. UI 는 별도로 `_track_colors` 에 본 색을 기억(10/5).

**예측 CSV 14열** (`src/pipeline/recorder.py` HEADER, `docs/data_formats.md` §1-A): `timestamp, frame_idx, track_id, bbox_x, bbox_y, bbox_w, bbox_h, is_speaking, confidence, fps, speaking_level, yaw, pitch, roll`
- 한 프레임의 얼굴 하나가 한 행. `is_speaking` = 그 프레임 `DisplayState.active` 에 있으면 1 (안정화 거친 화면 상태). `confidence` = 그 track 의 마지막 SpeakerEvent.score (없으면 빈칸). `speaking_level` = active 중 점수 최고 `primary`, 나머지 `secondary`, 비활성 빈칸. `fps` = 그 프레임 처리 fps. yaw/pitch/roll 소수 1자리.
- 함께 생성: `{tag}_fps.txt` 한 줄 `frames=N mean=.. min=.. max=.. p50=.. p05=..`, `{tag}_captions.jsonl` (CaptionEvent 한 줄씩, `--no-stt` 면 없음).
- **정답 라벨 형식**(`docs/data_formats.md` 결정 1, 아직 파일 없음): `data/labels/{영상}.csv` 헤더 `t_start,t_end,speaker,note`. speaker = 좌석 A~F, note 빈칸 = 발화 / `backchannel|laugh|cough|yawn|noise|offscreen` = 비발화. 동시 발화는 화자별 행 분리. 좌석 매핑 `data/labels/{영상}_seats.csv` 헤더 `seat,x1,y1,x2,y2` (0~1 정규화), 예측 박스 중심점 포함으로 매칭.
- AVA 형식(평가 스크립트 입력): 헤더 없음 `video_id, ts, x1, y1, x2, y2, label, entity_id`.

---

## 4. 모듈별 상세 (§3.2 용)

### 4.1 영상 입력
- 웹캠: `cv2.VideoCapture(--camera)`, 요청 해상도 `live.camera_width 640 × camera_height 480`, 카메라 fps 는 장치 기본 [미확인: 실제 적용 해상도는 장치에 따라 다를 수 있음]. 메인 스레드가 `cap.read()`. `--show` 면 ASD 에는 `frame.copy()` 를 넘기고 원본에 UI 합성.
- 파일: `cv2.VideoCapture(path)`, `fps = CAP_PROP_FPS or 25`. 
- 실패: 카메라 안 열림 → `RuntimeError('카메라를 열 수 없습니다…')` 종료. 프레임 읽기 실패 → 종료. 파일 오디오 트랙 없음 → `'오디오 트랙이 없는 영상입니다'` 종료.
- ASDWorker 로의 전달(웹캠): `submit_video()` 가 **최신 1장만 보관**, 이전 미처리 프레임은 대체되고 `건너뛴 영상` 카운트 증가(10/1 실측 0). 작업자는 "영상 분석 전 쌓인 오디오 전부 소진 → 영상 1장" 순서(10/5 `live.py` 70~75행).

### 4.2 얼굴 검출·추적 (DeepTalk InspireFace, 패키지 코드)
- 입력: VideoFrame RGB24. 출력: `FaceProfile` (id, track_id, face_rectangle{x,y,width,height}, head_pose{yaw,pitch,roll}, five_key_points 5점(눈2·코·입꼬리2), face_image, expand_face_image, best_face_embedding(512) …).
- 검출 신뢰도 임계 0.5 (`inspireface_detector.py` 92행). 트랙 평활·검출 간격 상수는 패키지 내부 [미확인: 값].
- 재식별: 트랙이 새로 생기거나 더 좋은 얼굴 이미지가 들어오면 임베딩을 뽑아 기존 face_id 와 매칭(`_match_existing_face`) → 같은 사람이면 기존 id 반환. 임계값 [미확인].
- 실패 모드: 얼굴 0명 → `last_faces=[]`, SpeakerEvent 없음, 테두리·자막 색 없음. 얼굴 폭 < 64px → 이벤트 제외(`asd.min_face_px`). 역광·측면: findings §G-2 에서 |yaw| ≥ 45° 도 정면 수준 판정.
- 실측: 640×360 2인에서 검출·추적 평균 230fps(findings §A), 320×180 로 줄여도 598개 얼굴 전부 검출.

### 4.3 음성 입력·VAD
- 마이크: PyAudio paInt16, 1ch, 16000Hz, `frames_per_buffer = live.audio_chunk_ms 30 → 480 샘플`, `exception_on_overflow=True`(오버플로 시 예외 → `[마이크 입력 실패]` → 전체 종료). 별도 스레드.
- `AudioFanout.feed(pcm)`: inbox 에 `('audio', 샘플시각, pcm)` put_nowait — 큐가 차면 `RuntimeError('ASD 입력 버퍼가 찼습니다…')` 로 **음성을 버리지 않고 중단**. 같은 PCM 을 STT 에 feed; STT 예외는 `stt_error` 에 저장하고 STT 만 끔.
- VAD(Silero, 패키지 기본값): `vad_threshold 0.5`, `prefix_padding_ms 300`, `min_voice_duration_ms 200`, `silence_duration_ms 500`, `abs_amplitude_threshold 0.01`(95퍼센타일 음량 검증). 상태: IDLE → TURN_START → TURN_CONTINUE/CONFIRMED → TURN_SILENCE → TURN_END(정상) / TURN_REJECTED(짧거나 조용함). ORT 세션 스레드 1개.
- 어댑터는 VAD 상태로 **발화 구간 목록 `speech`** 만 만들고, 패키지의 발화 단위 `evaluate()` 는 호출하지 않는다.

### 4.4 ASD 점수 산출 (LR-ASD ONNX + 패치)
- 모델 입력: 트랙별 112×112 gray 프레임 열 (1, T, 112, 112) @25fps, 오디오 MFCC (1, 4T, 13). 출력: 프레임별 로짓 (T,).
- **패치 1 리샘플** (`asd_patches._append_video_grid`): 원래 "직전 보관 프레임과 간격 ≥ 1/25초면 보관" → 30fps 입력이 15fps, 25fps 입력이 17fps 로 깎임(부동소수점 비교 실패). 25fps **격자**(다음 격자 시각 ≥ 이면 보관, 격자 += 0.04, 한 칸 이상 늦으면 재정렬)로 교체. 트랙 만료(`MAX_TRACK_AGE 5.0`초)도 벽시계 대신 `create_time` 기준.
- **패치 2 크롭** (`talknet_crop`): 원래 "타이트 bbox → 224 → 입꼬리 중심 112"(얼굴 하반부 확대) → 학습 관례 "bbox 를 `CROP_SCALE 0.40`(1.4배 상당) 확장 → 224 gray → 중앙 112". `ASD.append_video` 를 감싸 원본 프레임에서 크롭을 만들어 `FaceData.asd_crop` 에 싣고, `_extract_mouth_image` 가 그것을 우선 사용.
- **패치 3 `evaluate_frames`**: 위 2.2 참고. `apply()` 와 무관하게 항상 사용 가능.
- 효과(findings §K.2, §M.2, AVA val 1편 5분, `run_asd.py` 경로): 패치 1+2 로 AP 0.456 → 0.470, 슬라이딩 판정 + silence_clear 로 0.470 → **0.717**. 모델 상한(정답 박스 크롭) 0.846~0.849.
- 기각 실험(findings §I.4, §J.1): 입력 해상도 0.25×~2× 에서 AP 0.755~0.806 노이즈 수준, 2× 업스케일 −0.005 → **해상도 상향 폐기**. 시간 평활(이동평균·중앙값 5/11/25) ≤ 0. 창 2.0초 −0.5, 창 2.0/최근 1.0 −5.4. `duration_set` 전체 11개는 3.5배 느리고 −0.3.
- 비용: 틱당 ≈ 40ms/트랙(visual_frontend B=1 39ms, B=2 210ms 라 배치 금지), 0.3초 주기 → 2인 코어 1개의 ~33%, 4인 ~55%(findings §M.2 추정). 6인 미실측.

### 4.5 ASD 후처리 (불안정 원인 72% 가 여기)
- 원인 분석(findings §G-2, 12분 라이브 17,921행): 원래 패키지 판정(점수 > 0 이면 화자) 5,012건 중 28%는 64px 미만 얼굴, 57%는 점수 < 0.4 약한 오탐 → 신뢰 판정 28%.
- 현재 제품 경로의 후처리 = **① 얼굴 폭 필터 64px(어댑터) ② VAD 발화 구간 게이팅(어댑터) ③ stabilizer 히스테리시스(on 0.4 ×3프레임 / off 0.0 ×5프레임 / gap 0.12 / stale 0.8)**.
- 임계값 근거(findings §M.4, AVA 프레임 점수): thr 0.0 F1 .752 / 0.2 .773 / **0.4 .775** / 0.6 .764. SPEAKING 중앙값 +1.47, NOT 중앙값 −0.5 → on 0.4 / off 0.0.
- `run_asd.py` 의 SlidingJudge(최근 0.5초 평균 점수, silence_clear, 위치 기반 hold 0.8초)는 **제품 경로에 없음**. 제품 경로는 stabilizer(프레임 연속 카운트)로 대체. 두 방식의 AP 비교는 미실시.
- 조정 시 영향: `on_frames` ↑ → 점등 지연 ↑(프레임당 40ms) / `off_frames`·`stale_seconds` ↑ → 소등 지연 ↑, 화자 전환 겹침 ↑ / `eval_interval` ↓ → 반응 ↑, CPU ↑(0.2초면 틱 1.4배) / `min_face_px` ↓ → 원거리 얼굴 포함되나 오탐 ↑.

### 4.6 화자 임베딩 재식별 (설계안, 미구현)
- 패키지 보유: `speaker_detector/voiceprint.py` `SpeakerEmbeddingExtractor`(WeSpeaker `wespeaker_zh_cnceleb_resnet34.onnx`, 중국어 CN-Celeb 학습), `voice_profiles[track_id] = 임베딩`(EMA α 0.8). 패키지 `evaluate()` 안에서: 발화 ≥ 0.5초면 임베딩 추출 → 트랙 프로필과 코사인 유사도 → > 0.65 면 ASD 생략하고 그 트랙 확정, < 0.25 면 후보 제외(점수 −1.0), 사이면 `0.7·ASD + 0.3·유사도`.
- 우리 경로(`evaluate_frames`)는 이 로직을 타지 않음. 적용하려면 `asd_patches` 에 프레임별 점수 뒤 성문 보정 단계를 추가하고, 새 track 이 기존 프로필과 유사도 ≥ 임계면 "같은 사람" 신호를 SpeakerEvent 에 실어야 함 → **형식 변경(BREAKING)** 필요, 은찬과 협의 대상. 한국어 유사도 임계값 미실측.

### 4.7 STT (`src/stt/client.py`)
- 엔드포인트 `clovaspeech-gw.ncloud.com:50051`(고정, 다른 값이면 거부), gRPC `NestService/recognize` 양방향 스트리밍, 메타데이터 `authorization: Bearer {CLOVA_STREAM_SECRET_KEY}`(.env). proto: `NestRequest{type CONFIG|DATA, config|data}`, `NestData{chunk bytes, extra_contents json}`, `NestResponse{contents json}`.
- CONFIG: `{"transcription":{"language":"ko"}, "semanticEpd":{"skipEmptyText":false,"useWordEpd":true,"usePeriodEpd":true,"gapThreshold":800,"durationThreshold":3000}}` (`stt.language/gap_ms/segment_ms`). 응답 `config.status == "Success"` 를 받은 뒤 DATA 송신 시작(`connect_timeout 10`초).
- DATA: `feed(pcm)` 은 1초(32000바이트) 이하 int16 PCM, 큐 `queue_chunks 100`. `extra_contents {"seqId", "epFlag"}`. 응답 `transcription{text, startTimestamp, endTimestamp(ms), epFlag}` → `CaptionEvent(t_start=offset+ms/1000, …)`. 빈 텍스트는 버림. 응답 epFlag 는 요청에 epFlag=true 를 보냈을 때만 옴(공식 문서 확인 9/19).
- 종료: `finish()` 가 epFlag=true 빈 청크 → 마지막 자막 대기(`finish_timeout 15`) → 반환. `abort()` 즉시 취소.
- 재연결: 2.3 S7. 오류는 `STTError`, 키 값은 메시지에서 마스킹.
- 비용: 보낸 음성 시간만큼 과금. `--no-stt` 로 끌 수 있음. 실서버 통신은 10/8 은찬이 확인(실제 영상 30초 통합 → 자막 14개, 반복 음성 310초 → 270초 자동 교체·자막 125개). `docs/demo_verification_2026-10-08.md`.
- 자막 지연 특성: EPD 로 끊긴 **문장 단위**로만 도착(부분 결과 없음) → 말이 끝나고 최대 3초 뒤 한 덩어리.

### 4.8 자막–화자 정합 (`matcher.match_speaker`)
- 입력: CaptionEvent, history 의 SpeakerEvent 목록(최근 `history_seconds 30`초, 최대 `max_history_events 10000`). 파라미터 `score_threshold = asd.on_thr 0.4`, `min_coverage 0.6`.
- 로직: score ≥ 0.4 인 이벤트만 → 자막 구간과의 교집합을 트랙별로 모아 합침(중복 가산 방지) → **서로 다른 트랙의 교집합끼리 겹치는 구간이 있으면 None**(동시 발화) → 트랙별 총 겹침 길이 내림차순 → 후보 1명이면 그대로 반환(10/5 추가) → 최대 겹침 / 자막 길이 < 0.6 이면 None → 1·2위 동률이면 None → 1위 트랙.
- 자막이 history 보관 하한(`_history_floor`)보다 오래됐으면 추측하지 않고 None (`core.snapshot`).
- 늦게 도착한 SpeakerEvent 는 다음 snapshot 에서 기존 자막 색에 반영(자막 색이 바뀔 수 있음).

### 4.9 표시 안정화 — 2.4 참고.

### 4.10 세그멘테이션·테두리 렌더링 (`src/ui`)
- `ui.initialize(config)`: `validate_ui_config` → 폰트 탐색(`caption_renderer.FONT_CANDIDATES` 7개: AppleSDGothicNeo.ttc → AppleGothic → Arial Unicode → Noto Sans CJK(리눅스) → DejaVu; 없으면 FileNotFoundError) → PP-HumanSeg 모델 확보(`ui.model_cache ~/.cache/glitter`, URL·SHA256 검증, Git LFS 포인터 검출, 임시 파일 → atomic replace, `model_timeout 60`) → `cv2.dnn.readNet`(OpenCV 백엔드, CPU).
- `PPHumanSegmenter.segment(frame)`: 192×192 리사이즈 → RGB → (x/255 − 0.5)/0.5 정규화 → forward → 채널 0(배경)·1(사람) 을 원 해상도로 → `person > background` 마스크 → 5×5 타원 closing. 모델 Apache-2.0(OpenCV Zoo).
- `split_people_by_faces(mask, faces)`: 얼굴 중심 x 로 정렬 → 인접 중심의 중점을 경계로 세로 분할 → 각 좌석 구간에서 얼굴 박스와 겹치는 연결 성분(없으면 최대 성분)만 남김.
- `MaskCache(mask_fps 15)`: 트랙 구성이 바뀌거나 1/15초 지나면 재분할, 아니면 직전 마스크 재사용.
- `UIRenderer.render(frame, state, faces)` 순서(10/5 버전): ① active 의 색을 `_track_colors` 에 기억 ② 화면에 색 있는 사람이 1명이면 무색 자막에 그 색 부여(보정 b) ③ 색 있는 자막이 보이는 동안 같은 색 비활성 track 을 `held` 로 추가(보정 a) ④ `faces`(최대 `ui.max_people 6`) 로 마스크 분할 ⑤ 활성(+held) 트랙의 마스크 외곽에 `draw_mask_outline`(다른 사람 점유 영역과의 경계선은 제거) ⑥ 마스크 못 얻은 활성 트랙은 `draw_silhouette`(얼굴 박스 기준 머리 타원 + 목 사각형 + 어깨 타원 근사) ⑦ 자막 패널.
- 네온 스타일(`ui.neon`): 바깥 여백 8px, 선 두께 3px, 글로우 σ 8.0, 글로우 α 0.78, 선 α 1.0. 얼굴 크기에 따라 0.60~1.45 배 스케일(기준 170px). **마스크 내부는 칠하지 않음**(NFR-07).
- 성능: 3인 640×480 합성 프레임 렌더 평균 11.2ms / p95 16.7ms / max 66.9ms (마스크 캐시 포함, 9/29). 초기화 0.07초(모델 캐시 있을 때).
- 실패 모드: 분할 예외(cv2.error 등) → 캐시 비우고 bbox 실루엣 폴백. 폰트 없음 → 초기화 실패. 모델 해시 불일치 → 다운로드 실패, 기존 캐시 보존.

### 4.11 자막 패널 (`caption_renderer.draw_caption_panels`)
- Pillow 로 RGBA 오버레이 생성 후 BGR 합성. 스타일(`ui.caption`): 글꼴 24px, 최대 폭 화면의 76%, 패딩 25/11px, 패널 간격 8px, 하단 여백 42px, 모서리 반경 15, 테두리 3px, 글로우 9px, 배경 α 205, 중립색 `#CDD4DE`.
- 배치: 하단 중앙, `pipeline.max_captions 3` 개까지 세로 적층(최근 것 포함). 긴 문장은 글자 단위 줄바꿈(`_wrap_text`). 같은 (문구, 색, 크기) 조합은 LRU 캐시 재사용.
- 색: `caption.color` 있으면 그 색 테두리·글로우, None 이면 중립색. 자막이 없고 `ui.status_caption true` 면 폴백 문구(1명: "{색이름} 테두리 발화자가 발화 중입니다.", 2명: "두 발화자가 동시에 발화 중입니다.", N명: "N명의 …"). 색 이름 매핑 `renderer.COLOR_NAMES`(초록·주황·파랑·보라·노랑·분홍).

### 4.12 설정·로깅·기록
- 설정: `config.yaml` 단일 파일, 절별 담당(파일 상단 주석). 검증: `run_pipeline.py` 가 `live.*` 양수, `asd.eval_interval/eval_window/min_window/face_max_age/min_face_px` 양수, `eval_window ≥ eval_interval`, `audio_chunk_ms ≤ 1000`; `core.py` 가 `pipeline.*` 양수·`min_coverage` 0~1·`colors` 비어있지 않음·`asd.on_thr` 유한; `stabilizer` 가 `on/off_frames` 양의 정수, `off_threshold ≤ on_threshold`, `0 < max_gap ≤ stale`; `client.py` 가 `stt.*` 양수, `reconnect_seconds < 300`, `language ∈ {ko,en,ja}`; `ui` 는 `validate_ui_config`.
- 비밀값: `.env` 의 `CLOVA_STREAM_SECRET_KEY` 만. `python-dotenv` 로 읽음. gitignore.
- 기록: 웹캠·파일 모드 모두 `PipelineRecorder`(CSV/fps/JSONL, 웹캠은 10/8 부터). 웹캠 CSV timestamp 는 epoch 초. `scripts/results/` 는 gitignore.
- 평가 산출(`docs/eval_scripts.md` 결정 6·7, **미구현**): `eval_session.py` → `{tag}_eval.json`(ap, false_alarm, latency_p50/p90, miss_rate, fps_mean/p05 + config·commit·라벨 해시) + `docs/eval/results.md`.

---

## 5. 외부 인터페이스 (§3.5 용)

| 외부 | 사용 지점 | 입력 → 출력 | 호출 주기 |
|---|---|---|---|
| DeepTalk-ASD 0.3.1 (`ASDDetectorFactory(face_detector inspireface, turn_detector silero-vad, speaker_detector LR-ASD-ONNX).create()`) | `pipeline_adapter.__init__` | `append_video(VideoFrame, t) → FaceProfile[]`, `append_audio(AudioFrame, t) → Utterance`, 내부 세션 `sess_audio/sess_visual/sess_backend` 를 `evaluate_frames` 가 직접 호출 | 영상 매 프레임, 오디오 30ms, 평가 0.3초 |
| asd_patches 패치 지점 | `apply()` | ① `LRASDOnnxSpeakerDetector.append_video` 교체(리샘플) ② `ASD.append_video` + `LRASDOnnxSpeakerDetector._extract_mouth_image` 교체(크롭) | 어댑터 생성 시 1회 |
| 모델 파일 `~/.cache/deeptalk_asd` | 자동 다운로드(SHA256) | audio_frontend / visual_frontend / av_backend / silero_vad / wespeaker_zh_cnceleb_resnet34 .onnx + InspireFace `Pikachu` 팩 (총 46.7MB) | 시작 시 |
| CLOVA Speech gRPC | `stt/client.py` | 4.7 | 100ms 청크, 270초마다 스트림 교체 |
| PP-HumanSeg (OpenCV Zoo, Apache-2.0) | `ui/human_segmenter.py` | 192×192 RGB → (1,2,192,192) 점수 | 최대 15fps (`ui.mask_fps`) |
| WeSpeaker | 패키지 내부에서만 | 16kHz PCM ≥ 0.5초 → 임베딩 | 제품 경로 미사용 |
| ffmpeg | `run_pipeline.extract_audio`, `run_asd.py` | 영상 → s16le 16k mono PCM | 파일 모드 시작 시 1회 |
| ONNX Runtime 스레드 | 패키지 기본 (LR-ASD 3세션 기본 스레드 = 전 코어, VAD 1스레드), OpenCV 10스레드 | — | 10/1 확인. 과점유 가능성 있음, 미측정 |

---

## 6. config.yaml 전문과 의미 (부록 A 용)

(값은 2026-10-05 기준. 주석은 파일에 있는 것 + 코드 확인.)

**stt** — `chunk_ms 100`(run_stt 전송 단위), `queue_chunks 100`(송신 큐·자막 큐 크기 = 10초), `connect_timeout 10`, `finish_timeout 15`, `reconnect_seconds 270`(< 300 강제), `reconnect_attempts 3`, `reconnect_delay 1`, `language ko`, `gap_ms 800`(EPD 무음 끊기), `segment_ms 3000`(EPD 최대 길이).
**asd** — `model_dir ~/.cache/deeptalk_asd`, `on_thr 0.4`, `off_thr 0.0`, `eval_interval 0.3`, `eval_window 1.0`, `eval_recent 0.5`(run_asd 전용), `min_window 0.3`, `face_max_age 0.5`, `min_face_px 64`, `hold 0.8`(run_asd 전용), `persist 0.5`(run_asd utterance 모드), `speaking_threshold 0.4`(run_asd utterance 모드).
**live** — `audio_chunk_ms 30`, `input_queue_size 160`(오디오 4.8초분), `output_queue_size 10000`, `camera_width 640`, `camera_height 480`, `shutdown_seconds 20`, `report_interval 1`.
**pipeline** — `min_coverage 0.6`, `history_seconds 30`, `max_history_events 10000`, `caption_seconds 5`, `max_captions 3`, `display.on_frames 3`, `display.off_frames 5`, `display.max_gap_seconds 0.12`, `display.stale_seconds 0.8`, `colors` 6색 `#3BE8B0 #FFB347 #67B7FF #EF85FF #FFF176 #FF7F91`.
**ui** — `status_caption true`, `max_people 6`, `mask_fps 15`, `model_cache ~/.cache/glitter`, `model_url`(OpenCV Zoo raw), `model_sha256 552d8a98…df24`, `model_timeout 60`, `neon{outline_padding 8, outline_width 3, glow_sigma 8.0, glow_alpha 0.78, line_alpha 1.0}`, `caption{font_size 24, max_width_ratio 0.76, padding_x 25, padding_y 11, gap 8, bottom_margin 42, radius 15, border_width 3, glow_radius 9, background_alpha 205, neutral_color '#CDD4DE'}`.
**eval** — `utterance_gap_s 0.5`, `min_speech_s 0.3`, `overlap_min_s 0.3`, `boundary_tolerance_s 0.2`, `latency_report p90`. (라벨링·평가 집계용. 표시 로직은 안 읽음.)

패키지 내부 상수(코드에 박힘, 환경변수 `LRASD_*` 로만 조정): VAD `vad_threshold 0.5 / prefix_padding 300ms / min_voice 200ms / silence 500ms / amplitude 0.01`, `MAX_TRACK_AGE 5.0`, MFCC 25ms/10ms, 성문 임계 0.65/0.25, InspireFace 검출 신뢰도 0.5.

---

## 7. 체크포인트 재료 (§4 용) — 지금 실제로 확인 가능한 것

| 단계 | 정상 기준(코드·실측 근거) | 확인 방법 |
|---|---|---|
| 설치·모델 | `--check --no-stt` 가 "ASD 모델 / 파이프라인 설정 확인 완료" 출력(10/8 문구 변경); `~/.cache/deeptalk_asd` 에 onnx 5개 + Pikachu | `python scripts/run_pipeline.py --check --no-stt [--show]` |
| 단위 테스트 | 71개 OK | `python -m unittest discover -s tests -p 'test_*.py'` |
| 카메라·마이크 | `[진행]` 로그가 1초마다, 처리 영상 ≈ 30/초, 건너뛴 영상 0, 음성 초가 경과 시간과 ±0.3초 | 웹캠 20초 실행 (10/1 실측: 578프레임/19.5초, 드롭 0) |
| 얼굴 검출·추적 | N명 착석 시 `[화자 감지] track_id` 가 N개만 등장, 예측 CSV 의 track_id 종류 수 = N | CSV 집계 (9/13 라이브 실패 사례: 2~3명에 6개) |
| 패치 적용 | `asd_patches.apply()` 반환 `['resample(25fps grid)', 'crop(talknet cs=0.4)']`; 25fps/30fps 입력 모두 실효 25fps(findings §K.1) | 어댑터 생성 시 로그 [미확인: 어댑터가 반환값을 출력하지 않음] |
| ASD 점수 | AVA val 1편 5분, `run_asd.py` 경로 AP ≥ 0.72 유지(현재 0.717) | `eval_live_csv_map.py` + third_party 스크립트 (재현 명령 findings §I.5, §K.2) |
| 후처리 | 점수 0.4 미만만 있는 사람은 `is_speaking` 0; 켜짐→꺼짐 전환이 1프레임 단위로 토글하지 않음 | 예측 CSV 에서 track 별 is_speaking 런 길이 분석 |
| 자막 수신 | `[자막 수신] {"t_start","t_end","text"}`; 270초 근처에서 끊기지 않고 이어짐 | `run_stt.py --duration 330` — 10/8 확인됨(310초, 270초 교체, 자막 125개) |
| 정합 | 가짜 데이터 데모: 0~2초 A 발화 자막 → A 색, 4~6초 겹침 자막 → null, 13초 → 자막 없음 | `python scripts/run_pipeline_demo.py` (출력 고정) |
| UI | `--show` 창에 활성 화자 윤곽 + 하단 자막 패널; 3인 렌더 ≤ 17ms(p95) | 합성 프레임 측정(9/29) |
| 기록 | 파일 모드 CSV 헤더 14열 정확히 일치, 같은 파일 2회 실행 CSV 동일 | `diff` (9/25 확인) |

아직 **측정한 적 없는 것**: run_pipeline 경로 mAP, 오경보율, 표시 지연(p90), 3인 이상 실환경 fps, 6인 CPU 부하, STT 실서버 재연결, 한국어 성문 유사도.

---

## 8. 미결·리스크 사실 (§5.2 용)

| 항목 | 현재 상태 | 근거 |
|---|---|---|
| 색이 track(face_id) 에 종속 | 현행 유지 결정(9/22). InspireFace 재식별이 있으나 불완전 | findings §G-2, 9/22 미팅 3-1 |
| UI 자체 보정 2개 (10/5) | 설계 원칙과 충돌, 팀 논의 필요 | §0 표 |
| 표시 지연 하한 | VAD 확정(prefix 300ms·min_voice 200ms) + 평가 주기 0.3 + on 3프레임(0.12초) → 이론상 0.5초 이상 걸릴 수 있음. 실측 없음 | 패키지 기본값, config |
| 6인 CPU | 틱당 40ms×6 = 240ms/0.3초 → 코어 1개의 80% 추정 + 분할 15fps. 실측 없음 | findings §M.2 |
| ONNX 스레드 과점유 | LR-ASD 3세션·OpenCV 가 각각 전 코어 사용 → 끊김 가능성. 10/1 사용자가 "살짝 버벅임" 보고, 원인 미확정 | 10/1 조사 |
| 자체 평가 영상 없음 | AVA 영상으로만 튜닝. 7주차(10/16) 촬영 예정 | |
| 성문 재식별 | 미구현. 적용 시 SpeakerEvent 형식 변경 필요 | 4.6 |
| 동시 발화 표시 | 테두리 둘 다 가능, 자막 무색. 0.3초 전환 겹침 규칙은 평가에만 | 9/22 결정 |
| 평가 스크립트 | 변환기·eval_session.py 미작성 (상민, 촬영 전 목표) | docs/eval_scripts.md §3 |
| STT 자막 지연 | 문장 단위 도착(최대 3초) → 자막은 테두리보다 늦음. 설계상 허용 여부 미논의 | stt 설정 |
| 노인 대상 검증·회의 요약 | 미결 (멘토링 피드백) | 코드 근거 없음 |

---

## 9. 테스트 71개 구성 (10/8 `test_pipeline_file_execution.py` 2개 추가) (부록 C·체크포인트 근거)

| 파일 | 개수 | 검증 내용 |
|---|---|---|
| test_stabilizer.py | 11 | 3프레임 점등 / 5프레임 소등 / 중간 점수 유지 / 0.8초 만료 / 중복·역순 이벤트 거부 |
| test_pipeline.py | 11 | 시간 겹침 매칭, 동시 발화 None, 늦은 자막, 시간 역행 거부, step() 정상·지연·동시 발화, 단독 후보 색 유지(10/5) |
| test_live_pipeline.py | 9 | PCM 공유·샘플 시계, 큐 가득 참 시 중단, 종료 배출, 어댑터 소스 시간축, 오디오 우선 처리(10/5) |
| test_ui_preview.py | 8 | 14열 CSV → DisplayState 재구성 |
| test_ui_renderer.py | 7 | active 전체 렌더, 다인 마스크 경계, 자막 폴백, 자막색-테두리 동기화(10/5) |
| test_stt.py | 7 | 응답 → CaptionEvent, 키 없음 조기 실패, 270초 교체·시간 연속, 조기 종료 재시도 |
| test_ui_neon.py | 4 | 외곽만 그리고 내부 미변경, 복수 화자 |
| test_ui_model_cache.py | 4 | SHA256 검증, 캐시 재사용, LFS 포인터 거부, 실패 정리 |
| test_ui_pipeline_integration.py | 3 | `--show` 연결 지점(장치 없이) |
| test_ui_font.py | 2 | 폰트 후보 탐색 실패 명시 |
| test_recorder.py | 2 | CSV 헤더·fps 파일 |
| test_ui_mask_cache.py | 1 | 15fps 갱신·트랙 변경 시 즉시 갱신 |

전부 가짜 입력. 실제 영상·장치·서버 기반 테스트는 없음.

---

## 10. 명령어 모음 (부록 C 용)

```bash
source .venv/bin/activate                       # Python 3.12 전용. 3.13+ 불가(numpy 1.26.4 핀)
pip install -r requirements.txt
python -m unittest discover -s tests -p 'test_*.py'
python scripts/run_pipeline.py --check --no-stt --show
python scripts/run_pipeline.py --duration 30 --no-stt --show --microphone 1     # 웹캠, UI, STT 없음
python scripts/run_pipeline.py --duration 60 --show                             # STT 포함(과금)
python scripts/run_pipeline.py --source data/eval/x.mp4 --tag x --no-stt [--show]   # 파일 모드 + CSV/fps 기록
python scripts/play_neon_preview.py --source x.mp4 --csv scripts/results/x.csv --captions scripts/results/x_captions.jsonl
python scripts/run_stt.py --duration 10 --microphone 1                          # STT 단독(과금)
python scripts/run_pipeline_demo.py                                             # 가짜 데이터 매칭 확인
python scripts/run_asd.py --source <mp4> --tag <tag>                            # ASD 실측 래퍼(CSV·fps)
python scripts/eval/eval_live_csv_map.py --csv scripts/results/x.csv --gt-csv <AVA gt> \
       --offset 0 --fps 30 --width 640 --height 480 --eval-script scripts/eval/third_party/get_ava_active_speaker_performance.py
```

---

## 11. 일정 사실 (§5.3 용)

- 9/8~14 예비 검증(설치, fps, 라이브 12분, mAP 체계, 패치 1·2, 슬라이딩 판정) — findings.md
- 9/18 STT 클라이언트 / 9/21 파이프라인 뼈대·통합 입력 / 9/22 재연결 / 9/22 4주차 미팅(평가·포맷·라벨링 확정, config 통합) / 9/24 파일 입력·기록·stabilizer / 9/25 UI 요청서 / 9/29 UI 통합 머지 / 9/30~10/5 입력 안정화·미리보기 오디오·자막-테두리 동기화 — development_log.md, git log
- 예정: 6주차(10/9) 2차 멘토링·설계 보고서 제출 / 7주차(10/16) 촬영(3·4·6인 각 3분) / 8주차 라벨링·지연 실측 / 9주차(10/30) 중간 데모 / 13주차 측정 완료 / 14주차(12/4) 최종 — proposal.md
