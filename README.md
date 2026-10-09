# Glitter

청각장애인을 위한 실시간 화자 시각 강조 시스템
캡스톤디자인(1) 02분반 · 7조 (김상민 · 이은찬 · 종주원)

토론 영상에서 **지금 말하는 사람**을 실시간으로 찾아 테두리를 빛나게 표시하고, 자막을 그 화자의 색으로 연결한다.

- 화자 판정: [DeepTalk-ASD](https://github.com/huyyxy/DeepTalk-ASD) (음성 + 입 움직임, CPU 전용)
- 자막: 네이버 클로바 STT API
- 입력: 카메라 1대 + 마이크 1개

---

## 폴더 구조

```
Glitter/
├── src/
│   ├── asd/          # DeepTalk-ASD 래퍼 · 패치 (asd_patches.py)      — 상민
│   ├── stt/          # 클로바 STT 클라이언트                            — 은찬
│   ├── pipeline/     # 자막–화자 시간 정합 · 표시 안정화 · 동시 발화    — 은찬
│   └── ui/           # 테두리 발광 · 자막 패널 · 합성                   — 주원
├── scripts/
│   ├── run_asd.py            # ASD 단독 실행 (영상 / 웹캠)
│   ├── run_live.command      # 웹캠 실행 바로가기
│   └── eval/                 # mAP 평가 스크립트
├── docs/
│   ├── setup_notes.md        # 설치 기록 · 함정 정리 (막히면 여기부터)
│   ├── findings.md           # 예비 검증 결과
│   └── 검증요약.md
├── requirements.txt
├── .env.example              # API 키 템플릿
└── README.md
```

---

## 설치 (macOS · Apple Silicon 기준)

> **Python 3.12 필수.** 3.13 이상에서는 `numpy==1.26.4`가 설치되지 않아 실패한다.

```bash
# 1) 레포 받기
git clone https://github.com/Cau-soft-castone/Glitter.git
cd Glitter

# 2) 시스템 의존성
brew install python@3.12 portaudio ffmpeg

# 3) 가상환경 + 패키지
/opt/homebrew/opt/python@3.12/bin/python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 4) 모델 다운로드 (첫 실행 시 자동으로 되지만 미리 받아두면 편함, 약 47MB)
python -m deeptalk_asd download-models

# 5) API 키 설정
cp .env.example .env
# .env 파일 열어서 클로바 키 입력 (이 파일은 git에 올라가지 않음)
```

### 설치가 막히면

| 증상 | 해결 |
|---|---|
| numpy 설치 실패 | Python 버전 확인 → 3.12로 venv 다시 생성 |
| pyaudio 설치 실패 | `CFLAGS="-I$(brew --prefix portaudio)/include" LDFLAGS="-L$(brew --prefix portaudio)/lib" pip install pyaudio` |
| 웹캠 실행 시 권한 오류 | 시스템 설정 → 개인정보 보호 및 보안 → 카메라 / 마이크에서 터미널 허용 |
| `INVALID_PROTOBUF` | 모델 경로가 잘못됨. `~/.cache/deeptalk_asd` 사용 (스크립트 기본값) |

자세한 내용은 `docs/setup_notes.md`.

---

## 실행

```bash
source .venv/bin/activate

# 영상 파일로 ASD 테스트
python scripts/run_asd.py --source 영상.mp4 --tag test

# 웹캠 라이브
python scripts/run_asd.py --source webcam --duration 180 --tag session1
```

결과(CSV · 영상)는 `scripts/results/`에 저장되며 git에 올라가지 않는다.

---

## 협업 규칙

### 매번 하는 것

```bash
source .venv/bin/activate      # 터미널 열 때마다
git pull                       # 작업 시작 전

# ... 작업 ...

git add .
git commit -m "feat: 무엇을 했는지"
git push                       # 작업 끝
```

### 커밋 메시지 접두어

- `feat:` 기능 추가
- `fix:` 버그 수정
- `perf:` 성능 개선
- `docs:` 문서
- `chore:` 설정 · 잡일

### 올리면 안 되는 것 (gitignore로 막혀 있음)

- `.env` — API 키
- `.venv/` — 가상환경
- `data/`, `*.mp4`, `*.onnx` — 영상 · 모델
- `scripts/results/` — 실행 결과

---

## 모듈 간 데이터 형식 (2026-09-22 확정. `src/pipeline/events.py` 가 구현)

각자 담당 모듈은 아래 형식만 보고 개발한다. 외부 라이브러리(DeepTalk-ASD · 클로바) 형식은 래퍼 안에서만 다룬다.

**SpeakerEvent** — `src/asd` → `src/pipeline`
```python
{"t_start": 12.3, "t_end": 18.1, "track_id": 2, "score": 0.87, "bbox": (x, y, w, h)}
```

**CaptionEvent** — `src/stt` → `src/pipeline`
```python
{"t_start": 12.0, "t_end": 18.5, "text": "..."}
```

**DisplayState** — `src/pipeline` → `src/ui` (매 프레임)
```python
{
  "active":   [{"track_id": 2, "bbox": (x, y, w, h), "color": "#3BE8B0"}],  # 비어 있으면 아무도 표시 안 함
  "captions": [{"text": "...", "color": "#3BE8B0"}],                          # color=None → 동시 발화 구간
}
```

---

## 일정 요약

| 주차 | 내용 |
|---|---|
| 3–4 | 환경 구축 · 평가 기준 · 라벨링 규칙 |
| 5–8 | ASD 연동 · 테두리 · STT · 평가 영상 촬영 |
| 9 (10/30) | **중간 데모** — 테두리 + 자막 통합 |
| 10–13 | 시간 정합 · 안정화 · 동시 발화 · 성능 측정 |
| 14 (12/4) | **최종 데모** |

상세 일정과 요구사항은 제안서(PRD 레포) 참고.

## CLOVA STT 단독 실행

`src/stt/client.py`가 CLOVA Speech 스트리밍(gRPC) 연결을 담당한다.
기존 ASD 실행과 독립적으로 마이크 → 자막을 먼저 확인할 수 있다.

프로젝트 `.env`에 `CLOVA_STREAM_SECRET_KEY`를 설정한다. 값은 **스트리밍
도메인 → 설정 → 연동 정보 → Secret Key**이며 Client ID/Client Secret과 다르다.
키를 코드, README, Git에 넣지 않는다. 실행 시 음성이 CLOVA로 전송되고 이용 요금이 발생한다.

```bash
# 프로젝트 루트에서 실행 (python 별칭 영향을 피하려고 경로 지정)
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python scripts/run_stt.py --duration 30

# 파일 테스트: 16 kHz / mono / 16-bit PCM WAV
./.venv/bin/python scripts/run_stt.py --source /절대/경로/sample.wav

# 비용 없는 자동 테스트
./.venv/bin/python -m unittest discover -s tests -v
```

마이크 권한은 실행한 앱(VS Code 또는 터미널)에 허용한다.
자막은 터미널에 `{t_start, t_end, text}` JSON으로 출력한다.
`Ctrl+C`나 지정 시간 경과 시 마지막 응답을 기다리고 연결을 닫는다.
음성 입력이 넘치면 오류로 종료하고, CLOVA 스트림은 5분 제한 전에 자동 교체한다.

### 파이프라인에서 사용

`src`가 Python 모듈 경로에 있는 상태에서:

```python
from stt import ClovaSTT

client = ClovaSTT(time_offset=0.0).start()
try:
    # 공유 오디오 입력에서 받은 16 kHz / mono / int16 little-endian PCM bytes
    client.feed(pcm_bytes)  # 최대 1초, 네트워크를 기다리지 않고 큐에 넣음
    captions = client.poll()  # 준비된 CaptionEvent 목록, 자주 호출해야 함
    # 입력 종료 후 마지막 자막을 반드시 소비
    captions += client.finish()
finally:
    client.abort()
```

`start()`와 `finish()`는 대기하므로 영상 프레임 루프 밖에서 호출한다.
시간은 **STT로 전달한 첫 오디오 샘플부터 경과한 초 + time_offset**이다.
ASD와 통합할 때 같은 오디오와 공통 시작 시각을 사용해야 한다.
현재 `run_asd.py`의 웹캠 CSV는 epoch 초이므로 비교하려면 첫 오디오의 epoch를
`time_offset`으로 전달해야 한다. 도착 시각을 발화 시각으로 사용하지 않는다.
각 자막에는 해당 구간의 텍스트만 담으며 이전 자막 전체를 반복해서 붙이지 않는다.

`config.yaml`의 `stt`에서 청크 길이, 버퍼 크기, 연결/종료 대기 시간,
묵음 기준과 자막 구간 길이를 조정한다. 이 값은 자막 생성 기준이며
전체 지연 500ms를 보장하지 않는다. ASD 영상·화자 색상 연결은 후속 통합 작업이다.

API 규격: https://api.ncloud-docs.com/docs/ai-application-service-clovaspeech-grpc
`nest_pb2.py`는 함께 둔 `nest.proto`에서 생성한 메시지 정의다.

## 파이프라인 뼈대 (1단계)

가짜 화자·자막 이벤트를 연결하는 테스트용 뼈대다. 실제 입력 실행은 아래 통합 명령을
참고한다. `DisplayState`의 화자 테두리와 자막은 `--show` 옵션으로 표시한다.

```bash
./.venv/bin/python scripts/run_pipeline_demo.py
```

API 호출 없이 터미널에서 시간 매칭·동시 발화 무색 처리·자막 만료를 확인한다.

## 파이프라인 통합 입력 (2단계)

```bash
# 모델과 설정만 확인 (카메라/마이크/API 호출 없음)
./.venv/bin/python scripts/run_pipeline.py --check

# 실제 카메라 + 마이크 + CLOVA: 기본 30초
./.venv/bin/python scripts/run_pipeline.py --duration 30

# CLOVA 호출 없이 카메라/마이크/ASD만 점검
./.venv/bin/python scripts/run_pipeline.py --duration 10 --no-stt

# 영상 파일을 처음부터 끝까지 재현 가능하게 처리하고 결과를 저장
./.venv/bin/python scripts/run_pipeline.py --source data/eval/sample.mp4 --tag sample --no-stt
# --duration N 을 붙이면 파일의 앞 N초만 처리한다. --no-stt를 빼면 CLOVA 사용 요금이 발생한다.

# 영상 파일을 처리하면서 UI 창 표시
./.venv/bin/python scripts/run_pipeline.py --source data/eval/sample.mp4 --show --no-stt

# 웹캠·마이크와 UI 창 표시
./.venv/bin/python scripts/run_pipeline.py --duration 30 --show --no-stt
```

`--show`를 지정하면 `Glitter · Speaker UI` 창에 화자 테두리와 자막을 표시한다.
Q 또는 Esc로 정상 종료하며, 옵션을 생략하면 창·UI 모델·네트워크를 사용하지 않는다.
카메라와 마이크는 실제로 사용한다.
VS Code 또는 터미널의 카메라·마이크 권한을 허용해야 한다.
`--camera 0`으로 카메라를 선택한다. 마이크는 생략 시 시스템 기본 입력 장치를 사용하며, `--microphone 0`처럼 번호 또는 `--microphone MacBook`처럼 이름 일부(대소문자 무시)로 선택할 수 있다. 같은 이름이 여러 개면 첫 입력 장치를 선택한다. 시작 시 `[마이크] 번호: 이름`을 확인한다. Ctrl+C로 종료한다.

터미널에 `[진행]`, `[화자 감지]`(추적 ID와 색), `[자막 수신]`, `[매칭]`이 출력된다.
마이크 PCM은 한 번 읽어 ASD와 STT에 동일하게 전달하며, 음성 샘플 수를 시간 기준으로 쓴다.
네트워크와 ASD 처리는 영상 캡처 루프와 분리한다. ASD 처리가 잠시 밀리면 영상 프레임은
최신 입력으로 대체하고, 작업자는 오디오와 최신 영상을 번갈아 처리한다. 오디오 PCM은 버리지 않는다. STT 연결 실패가 발생하면
자막 연결을 중단하고 ASD 입력을 유지한다. 초기 연결 실패는 실행 자체를 중단한다.

ASD 프레임 점수는 기존 `evaluate_frames` 패치를 사용하는 원시 로짓이며 확률이 아니다.
이번 어댑터는 성문 융합을 쓰지 않는다. 발화 구간의 영상/음성 시각을 공통 세션 초로
변환한다. 최초 마이크 시작과 카메라 시계는 소프트웨어 기준이며 장치 지연 보정은 추후 측정한다.
같은 추적 ID는 세션 내 같은 색을 쓰지만 ID가 바뀐 동일 인물의 재식별은 아직 구현하지 않았다.
색상표를 모두 사용한 후 새 ID는 무색 처리한다.

테두리/자막 UI는 `active` 전체와 `captions`를 그대로 렌더링한다. 인물 재식별은 아직 구현하지 않았다.
늦은 ASD 응답이 도착하면 현재 표시 중인 자막 색이 바뀔 수 있다.
영상이 너무 늦거나 얼굴이 작으면 해당 구간은 무색일 수 있다.

검증: 자동 테스트, 모델 로딩, 저장 영상과 무음 PCM의 실제 ASD 처리는 확인했다.
개발 실행 환경에서는 카메라 권한이 거부되었으나, 사용자 실행 화면에서 실제 음성의
자막 수신과 한 구간의 색 배정은 확인했다. 일부 구간은 무색이다.
두 사람 이상의 자막 배정 정확도, 처리 지연과 실시간 fps는 추가 검증이 필요하다.

저장된 14열 예측 CSV는 원본 영상과 함께 별도 UI 미리보기로 재생할 수 있다.
`--captions`에는 필요할 때만 CaptionEvent JSONL을 지정한다.

```bash
./.venv/bin/python scripts/play_neon_preview.py \
  --source data/eval/sample.mp4 \
  --csv scripts/results/sample.csv \
  --captions scripts/results/sample_captions.jsonl
```

Q 또는 Esc로 종료한다.
미리보기 실행 시 `ffplay`가 있으면 원본 영상의 오디오도 함께 재생한다. Space로 영상과
오디오를 함께 일시정지/재개하고, A/D 이동과 R 재시작 시 오디오도 같은 시점으로 맞춘다.
장치에 따라 시작 지연이 다르면 `GLITTER_AUDIO_STARTUP_DELAY=0.3`처럼 보정값(초)을 지정할 수 있다.


## 화자 표시 안정화 (3단계 중 파이프라인 담당 범위)

기존 통합 실행 명령으로 `[매칭]`의 `active`에 화자 ID·얼굴 위치·색을 전달한다.
`--show`를 지정하면 UI 담당 모듈이 이 목록과 `captions`를 창에 그린다.
ASD 판정과 외부 데이터 형식은 바꾸지 않는다.

- `asd.on_thr` 이상 **3개 연속 프레임**이면 점등한다.
- `asd.off_thr` 미만 **5개 연속 프레임**이면 소등한다. 중간 점수는 현재 상태를
  유지하고 연속 횟수는 초기화한다. 점수는 확률이 아닌 원시 로짓이다.
- 같은 화자의 중복·역순·겹치는 이벤트는 점등 횟수로 세지 않는다.
  프레임 구간 사이 공백이 `max_gap_seconds`(0.12초)를 넘으면 연속 상태를 초기화한다.
- 마지막 분석 구간 끝에서 `stale_seconds`(0.8초)가 지나면 소등한다. 결과가 도착한
  시각으로 유효 시간을 연장하지 않는다. 침묵으로 ASD 이벤트가 멎을 때도 이 규칙을 쓴다.
- 두 사람이 각각 조건을 만족하면 둘 다 표시할 수 있다. 동시 발화 자막은 계속 무색이다.
- 같은 추적 ID의 색은 유지한다. 팔레트를 초과한 ID는 테두리에 넣지 않는다.
  얼굴 재식별은 아직 없고, 얼굴 위치는 마지막 ASD 이벤트의 위치다.

```bash
# 장치/API 없이 점등 → 잠깐 낮은 점수 유지 → 소등 → 만료 확인
./.venv/bin/python scripts/run_pipeline_demo.py

# 실제 입력 (음성이 CLOVA로 전송되며 요금 발생)
./.venv/bin/python scripts/run_pipeline.py --duration 30
```

설정값은 임시값이다. 3프레임이라는 조건이 화면 지연 120ms를 보장하지는 않는다.
ASD 평가 주기·처리 지연이 더해지며 실제 두 사람 입력으로 조정해야 한다.
이번 검증은 자동 테스트와 가짜 장치 통합 실행이다. 실제 카메라의 표시 정확도와
전체 지연 500ms 목표는 아직 확인하지 않았다.

## 중간 데모 실행 (2026-10-08)

프로젝트 폴더의 터미널에서 실행한다. 현재 단계는 실행 흐름을 완성하는 단계이며,
정확도·FPS·500ms 지연 목표 달성을 의미하지 않는다.

```bash
# 1. 장치/API를 사용하지 않는 준비 점검
./.venv/bin/python scripts/run_pipeline.py --check --no-stt

# 2. 카메라 + 마이크 + CLOVA + 테두리/자막 화면: 3분
./.venv/bin/python scripts/run_pipeline.py --show --duration 180 --microphone MacBook --tag demo_live

# 3. 기존 녹화 파일로 같은 파이프라인 실행 (소리가 포함된 원본 영상 필요)
./.venv/bin/python scripts/run_pipeline.py --source "영상.mov" --duration 30 --show --tag demo_file
```

실행 창에서 Q/Esc, 터미널에서 Ctrl+C로 종료한다. CLOVA 사용 시 요금이 발생한다.
매번 다른 `--tag`를 주면 이전 결과를 덮어쓰지 않는다.
웹캠과 파일 실행 모두 `scripts/results/`에 `{tag}.csv`, `{tag}_fps.txt`,
`{tag}_captions.jsonl`을 저장한다. `--no-stt` 실행에는 자막 파일이 없다.
웹캠 원본 영상/음성을 녹화하는 기능은 포함하지 않는다.
웹캠 CSV 시각은 epoch 초, 자막은 세션 시작 기준 초다. 파일 CSV/자막은 미디어 초다.
웹캠 CSV는 화면 갱신 시점의 최신 ASD 얼굴 정보와 파이프라인 상태를 기록하며,
ASD가 모든 카메라 프레임을 분석했다는 의미는 아니다.
FPS 파일 역시 전체 시스템 성능 목표 달성의 증거로 사용하지 않는다.
UI 내부의 테두리 유지 효과는 파이프라인 CSV의 점등 상태와 다를 수 있다.

파일 입력은 분석용이며 원래 영상 속도로 오디오를 함께 재생하는 플레이어가 아니다.
분석 결과를 소리와 함께 보려면 기존 `play_neon_preview.py`에 원본 영상,
생성된 CSV와 자막 JSONL을 지정한다. `--duration`은 영상과 음성 모두 앞 N초로 제한한다.

내일 확인할 순서: 한 명씩 발언 → 침묵 → 빠르게 화자 교대 → 짧은 동시 발언 → 정상 종료.
확인 항목은 화면·자막이 나오는지, 화자와 자막 색이 연결되는지, 종료 후 결과가 남는지다.
동시 발언/불확실한 구간의 무색 자막은 허용한다. 동일 인물의 추적 ID가 바뀌었을 때
색이 바뀌는 문제는 아직 남아 있으며, 재식별 정책은 후속 작업이다.
