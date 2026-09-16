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

## 모듈 간 데이터 형식 (초안, 3주차에 확정)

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
