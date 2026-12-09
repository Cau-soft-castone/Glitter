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
│   ├── proposal.md           # 제안서 요약 (FR/NFR 번호 기준)
│   ├── evaluation.md         # 라벨링 규칙 · 저장 포맷 · 평가 스크립트
│   ├── experiments.md        # 날짜순 실험·측정 기록 (§1~8)
│   ├── recording_scripts.md  # 3인 촬영 대본과 녹화 방법
│   ├── development_log.md    # 작업 기록
│   ├── system_overview.md    # 프로그램 전체 설명
│   └── design/               # 설계 보고서
├── requirements.txt
├── .env.example              # API 키 템플릿
├── LICENSE                   # MIT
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
  "captions": [{"text": "...", "color": None, "overlap_colors": ["#3BE8B0", "#FFB347"]}],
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
동시 발화 자막은 `color=None`을 유지하고 `overlap_colors`에 이미 배정된 화자 색을 자막 구간의 마지막 bbox x 기준 왼쪽부터 담는다. 배정된 색이 2개 미만이거나 판정 불가·기록 만료·단일 화자이면 빈 리스트다. UI는 두 색 이상일 때 중립색 패널 왼쪽에 점을 그린다. `ui.caption_dot_px` 기본값은 10px(점 사이 4px), 0이면 숨긴다. 기존 호출자의 필드 생략도 허용한다. 점의 색은 자막 수명 동안 예약하지 않는다.

자막 화자 규칙: 두 트랙 발화가 자막 안에서 `pipeline.overlap_min_s`(0.5초) 이상 겹치면 동시 발화로 보고 무색, 그보다 짧은 겹침은 교대로 보고 **자막 끝에 가장 가까운 트랙**의 색을 붙인다 (11/3, `src/pipeline/matcher.py` 머리말).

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

# 두 노트북 중계. 표시 지연(config pipeline.display_delay_s, 1.0초)이 자동 적용돼 테두리·자막이 발화 시점에 맞는다 (끄려면 --display-delay 0)
./.venv/bin/python scripts/run_pipeline.py --relay --duration 300
```

`--show`를 지정하면 `Glitter · Speaker UI` 창에 화자 테두리와 자막을 표시한다.
Q 또는 Esc로 정상 종료하며, 옵션을 생략하면 창·UI 모델·네트워크를 사용하지 않는다.
카메라와 마이크는 실제로 사용한다.

**표시 지연** (`config.yaml pipeline.display_delay_s`, **1.0초**, 방 모드 `--relay` 에서만 자동 적용. `--display-delay N` 으로 덮어씀): 화면을 N초 늦게 내보내고,
그 사이 도착한 화자 판정·자막을 "그 프레임 시각"의 상태로 그린다. ASD 는 발화보다 0.3~0.5초, CLOVA 자막은 문장 끝보다
0.7~1.5초 늦게 온다. 1.5초면 자막이 거의 다 문장 끝에 맞지만 11/10 모임 체감에서는 "자막이 입보다 먼저" 로 느껴졌고, 1.0초가 자연스러웠다
(자막 절반은 문장 끝에, 나머지는 0.3~0.5초 뒤). 화면 전체가 실제보다 N초 늦으니 한 방에서 노트북 1대로 같이 볼 때(`--show`)는 0 이다.
파일 모드(평가)에는 적용되지 않는다 (`src/pipeline/delay.py`, 2026-11-09 · 기본값 2026-11-10).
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
- 두 사람이 각각 조건을 만족하면 둘 다 표시할 수 있다. 자막은 두 발화가 0.5초 이상 겹칠 때만 무색이고,
  교대 때 생기는 짧은 겹침은 자막 끝에 가장 가까운 화자의 색을 받는다.
- 동시 점등은 **최대 `display.max_active`(2)명**. 셋 이상이 조건을 만족하면 마지막 점수 상위 2명만 테두리를 켠다 (11/20 팀 결정).
  밀린 트랙의 점등 상태·색은 그대로라 다시 올라올 때 점등 절차를 다시 밟거나 색이 바뀌지 않는다. 0 이면 제한 없음.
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

## 두 노트북 중계 (2026-11-06) · 방 만들기·입장 (2026-11-09)

한 노트북으로는 청각장애인 참가자가 타이핑하기 어렵다(노트북과 거리). 그래서 **처리용 맥(서버)** 이 카메라·마이크를 받아 파이프라인을 돌리고, 다른 기기(노트북·폰·태블릿)는 **브라우저로 접속만** 한다. 줌 1:1 통화처럼 각자 "상대 카메라 크게, 내 모습 작게". 구현은 `src/relay/` (QR 생성용 `qrcode` 외 표준 라이브러리). 튜닝값은 `config.yaml` `relay` 절.

### 방 만들기 → 입장 (2차 멘토링 "맥을 서버로" 반영)

```bash
# 처리용 맥: 더블클릭 실행 파일. 서버가 뜨고 브라우저에 호스트 페이지가 열린다 (터미널 명령 불필요)
# 시작할 때 "1) 같은 Wi-Fi  2) 외부에서도 참석" 을 묻는다. 2 는 --tunnel (cloudflared 필요. 아래 "다른 인터넷에서 입장")
scripts/start_room.command
# 묻지 않고 바로 2번 (외부 참석)
scripts/start_room_internet.command
# 같은 것. 옵션은 그대로 전달: --display-delay 0 (지연 끔), --microphone MacBook 등
./.venv/bin/python scripts/run_pipeline.py --relay
# 측정 스크립트용: PIN 을 미리 줘서 호스트 페이지 없이 바로 시작
./.venv/bin/python scripts/run_pipeline.py --relay --pin 1234 --duration 120 --no-stt --tag fps_relay0
```

1. 실행하면 모델을 올린 뒤 **대기 상태**로 서버만 뜬다. 카메라·마이크는 아직 안 켠다. 맥 브라우저에 `https://localhost:8765/host` 가 열린다 (이 맥에서만 열리는 페이지).
2. 호스트 페이지에서 **방 이름·PIN(숫자 4~8자리, 기본 무작위 4자리)** 을 정하고 [방 열기]. 페이지에 PIN·입장 주소·**QR 코드**·접속자 수가 뜬다. 카메라는 아직 안 켜진다 — 말하는 쪽 노트북이 들어와 카메라·마이크를 올리기 시작하면 판정이 시작된다 (기본 `relay.input: remote`).
3. 다른 사람은 폰으로 QR 을 찍거나 주소(`https://<맥 주소>:8765/join`)를 열어 PIN 을 넣고 "나는 어느 쪽인가요?" 에서 역할(**글로 대화해요** `/` · **말로 대화해요** `/hearing`, 2026-11-18 문구)을 고른다. **'말로 대화해요'는 말하는 쪽 노트북 1대만** — 서버가 영상 슬롯을 하나만 두므로 둘 이상이 올리면 섞인다. 3인 토론이면 그 노트북 1대 앞에 같이 앉는다. 쿠키가 발급되고 그 뒤로는 모든 경로가 열린다. PIN 없이는 영상·문장 경로 전부 401/`/join` 으로 돌아간다 (학교 Wi-Fi 에서 아무나 문장을 넣던 문제 해결). 두 화면 모두 **[나가기]** 버튼이 있다 — 카메라·마이크를 끄고 쿠키를 지운 뒤 입장 페이지로 돌아간다 (`/leave`, 2026-11-10). 다시 들어오려면 PIN 을 다시 넣는다.
4. 끝낼 때는 호스트 페이지 [방 닫기] 또는 터미널 Ctrl+C. `--relay` 에서는 `--duration` 을 안 주면 호스트가 종료할 때까지 돈다 (11/6 "30초 뒤 조용히 종료" 함정 제거).

경로 요약: `/host` `/host/status` `/host/qr.svg` `/host/start` `/host/end` (맥에서만) · `/join` `/room` (공개) · 나머지(`/`, `/hearing`, `/stream`, `/camera`, `/say`, `/typing`, `/messages`, `/input/*`) 는 PIN 쿠키 필요.

**판정 입력 (2026-11-18 결정, 11/10 의 호스트 선택 제거).** 호스트(장애인 쪽 노트북)는 서버만 돌리고, 말하는 쪽 노트북 1대가 '말로 대화해요'(`/hearing`)로 들어와 카메라(JPEG 25fps, 960px)와 마이크(16kHz PCM 100ms)를 올리면 맥이 판정한다. 1:1 이든 3인 테이블이든 같다 — 테이블이면 그 노트북 1대를 말하는 사람들 앞에 둔다. 호스트 페이지에서는 더 이상 고르지 않는다. 지켜야 할 조건 세 가지: ① 카메라를 올리는 기기는 1대, ② 3인이면 얼굴이 작아지므로 960px 로 실기 확인(안 되면 `relay.input_width` 1280, 단 학교 Wi-Fi 에서 버거움), ③ 그 노트북 마이크 하나로 전원 소리를 받는다.

| `relay.input` | 판정에 쓰는 카메라·마이크 | 용도 |
|---|---|---|
| **remote** (기본) | '말로 대화해요' 노트북 브라우저가 올리는 것 | 데모 전부 |
| mac | 이 맥의 카메라·마이크를 파이썬이 직접 연다 | 평가·비상용. `--input mac` 또는 config 로만 켠다. 호스트 페이지가 안내 문구를 바꿔 보여 준다 |

참가자 기기 모드(remote)에서는 맥의 카메라·마이크를 열지 않고, 첫 소리 청크가 도착한 시점을 세션 원점으로 잡는다. 소리는 마이크 경로와 똑같이 샘플 수로 시계를 만들고, 유실된 청크는 브라우저가 붙인 샘플 번호로 알아내 무음으로 채운다 (`src/relay/remote_input.py`). 브라우저 없이 t1 영상·음성을 올려 검증: 판정 프레임 일치 0.947(파일 모드 대비), 자막 시각 동일, 처리 22fps (`experiments.md` §13). **브라우저 실기(카메라·마이크 권한, 워크렛)는 모임 2 에서 확인.** 11/9 종단 확인: 대기 → 방 생성 → 입장 200 / 틀린 PIN 403 / 방 열기 전 409 → 호스트 종료 → exit 0. 테스트 `tests/test_relay_room.py`.

| 화면 | 주소 | 크게 | 작게(우측 상단) | 그 외 |
|---|---|---|---|---|
| 장애인용 노트북 | `https://<이름>.local:8765/` | 테두리·자막이 합성된 Glitter 영상 | 내 카메라(상대에게 보이는 모습) | 입력창 + 내가 보낸 문장. Enter 로 확정 |
| 비장애인용 노트북 | `https://localhost:8765/hearing` | 장애인 노트북 카메라 | Glitter 영상(상대에게 보이는 화면) | 타이핑된 문장 크게. 입력 시작하면 **입력 중** 배지와 초안이 실시간으로 뜬다 |

```bash
# 처리용 맥 (파이프라인 실행). --show 는 선택(로컬 OpenCV 창도 띄울 때). 방 모드는 위 절 참고
python scripts/run_pipeline.py --source webcam --relay --tag session1
```

방을 만들면 접속 주소를 찍는다. 같은 네트워크여야 한다. **학교 Wi-Fi(CAU, IPv4 10.210.x)는 11/6 실측에서 기기 간 통신이 됐다** — 둘 다 같은 이름의 학교 Wi-Fi 에 붙이면 숫자 주소로 바로 접속된다 (`docs/experiments.md` §10). 안 되는 망이면 폰 핫스팟에 둘 다 붙이거나 USB-C 케이블로 직결한다. 주소는 반드시 `https://` 로 열고 첫 접속의 인증서 경고를 한 번 통과한다 (`http://` 는 하얀 화면). 주소는 `https://<이름>.local:8765/` 처럼 **Bonjour 이름을 먼저** 찍는다 — 아이폰 핫스팟은 IPv6 전용망이라 숫자 IPv4 주소가 없을 수 있다(`docs/setup_notes.md` 함정 6). 서버는 IPv4·IPv6 둘 다 받는다.

**첫 접속 때 두 번 허용한다.** (1) 브라우저가 "연결이 비공개로 설정되어 있지 않습니다" 경고를 띄운다 → 고급 → 이동(안전하지 않음). 자체 서명 인증서라 그렇다. 브라우저가 `http://` 에서는 카메라를 못 켜기 때문에 HTTPS 가 기본이다(`relay.https: false` 로 끄면 장애인 쪽 카메라가 안 나온다). (2) 장애인용 페이지가 카메라 권한을 묻는다 → 허용. macOS 방화벽 팝업도 허용.

**다른 인터넷에서 입장 — `--tunnel` (2026-11-19).** 위 주소는 사설 IP·`.local` 이라 같은 Wi-Fi 가 아니면 닿지 않는다. 다른 Wi-Fi·LTE 기기도 받으려면
`--relay --tunnel` 로 띄운다. 맥에 `brew install cloudflared` 한 번(계정·로그인 없음). 참가 기기는 아무것도 안 깐다.

```bash
brew install cloudflared                                     # 맥에만, 한 번
./.venv/bin/python scripts/run_pipeline.py --relay --tunnel
```

- 시작 때 `[터널] 인터넷 어디서나 입장: https://<무작위 단어>.trycloudflare.com/join` 이 찍히고, 호스트 페이지의 QR·입장 주소 첫 줄이 이 주소가 된다. 주소는 실행마다 바뀐다.
- Cloudflare 정식 인증서라 **인증서 경고가 없고** 카메라도 바로 켜진다. 입장은 같은 PIN. 터널을 지나온 요청은 맥 안에서 127.0.0.1 로 들어오지만 Cloudflare 가 붙이는 `Cf-Connecting-Ip` 헤더로 외부로 판정해 호스트 페이지는 열리지 않는다 (`src/relay/server.py _is_local`, 테스트 `tests/test_relay_room.py`).
- 영상·소리가 Cloudflare 를 한 번 거친다. 11/19 맥 자체 실측(집 Wi-Fi, 브라우저 대신 파이썬): 작은 요청 왕복 p50 60ms·최대 180ms, 35KB 한 장 직렬 업로드 107ms. 그래서 영상 업로드를 **동시 3장**(`relay.input_inflight`)으로 바꿨고 순서가 뒤집힌 장은 서버가 촬영 시각으로 버린다(6초 114장 중 5장). 그 상태로 19fps. 더 필요하면 `input_inflight 4~5`, 소리 지연이 쌓이면 `input_audio_ms 200`. **실제 브라우저·다른 망·표시 지연(NFR-03)은 미측정.** 구현 `src/relay/tunnel.py`, 터널이 죽으면 호스트 페이지 입장 주소 제목에 표시된다.
- 공개 주소가 DNS 에 퍼지기까지 7~20초. 그 전에 열면 "없는 주소" 응답이 1분 캐시되므로 시작 단계에서 풀릴 때까지 기다린 뒤 주소를 찍는다.
- **체감 지연이 같은 Wi-Fi 보다 0.3초쯤 더 있다.** 맥 → 보는 쪽 합성 영상(MJPEG 15fps, 한 장 57KB)이 직결 21ms 대신 터널에서 p50 208ms·p90 318ms, 말하는 쪽 업로드도 약 100ms 더 걸린다. 표시 지연 1.0초에 이게 더해진다. 한 장씩 긴 폴링으로 바꿔 봤으나 400ms·3~6fps 로 더 나빠 MJPEG 유지. 소리 직렬 업로드는 청크당 40ms 라 밀림이 쌓이지 않는다(30초 확인). 집 Wi-Fi 업로드 폭이 좁으면(실측 약 12Mbit/s) `relay.stream_fps 10`·`jpeg_quality 50`.

- 프레임 루프는 최신 프레임을 슬롯에 복사만 하고(`RelayServer.publish`, 720p 기준 1ms 미만), JPEG 인코딩·전송은 별도 스레드가 `relay.stream_fps` 주기로 한다. 파이프라인·ASD·STT 코드는 건드리지 않는다.
- 장애인 노트북 카메라는 그쪽 브라우저가 `relay.cam_fps` 로 JPEG 를 올리고(`POST /camera`), 비장애인 페이지가 `/camera-stream` 으로 받는다.
- 타이핑 문장은 `scripts/results/<tag>_typed.jsonl` 에 세션 시각과 함께 남는다.
- 파일 모드(`--source <영상> --relay`)도 같은 방식으로 송출되므로 카메라 없이 화면 배치를 점검할 수 있다.
- 11/6 파일 모드 실측: 송출 14~15fps, 720p JPEG 한 장 51~62KB (약 1MB/s), 문장 전달 지연 0.3초 미만(long-poll).

---

## 라이선스

MIT License (`LICENSE`). 화자 판정 모델 DeepTalk-ASD 도 MIT 라이선스로 공개된 것을 학습 없이 그대로 쓴다.
