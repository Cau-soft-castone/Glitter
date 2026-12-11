# Glitter

청각장애인을 위한 실시간 화자 시각 강조 시스템
캡스톤디자인(1) 02분반 · 7조 (김상민 · 이은찬 · 종주원)

대화 영상에서 **지금 말하는 사람**을 실시간으로 찾아 그 사람의 몸 윤곽에 빛나는 테두리를 그리고, 자막을 그 화자의 색으로 연결한다.

- 화자마다 고유한 색의 테두리를 켠다. 동시에 최대 2명까지 표시한다.
- 자막에 말한 사람의 색을 붙인다. 두 사람이 동시에 말한 자막은 무색으로 두고 두 화자의 색 점을 찍는다.
- 두 노트북 중계 모드에서는 청각장애인 참가자가 문장을 입력하고, 상대는 그 문장을 크게 본다.

| 구성 | 사용 기술 |
|---|---|
| 화자 판정 | [DeepTalk-ASD](https://github.com/huyyxy/DeepTalk-ASD) (음성 + 입 움직임, GPU 없이 CPU 로 동작) |
| 자막 | 네이버 클로바 Speech 스트리밍 STT |
| 입력 | 카메라 1대 + 마이크 1개 |

## 동작 방식

1. 카메라 영상과 마이크 소리를 한 번 읽어 화자 판정과 자막에 똑같이 나눠 준다. 두 결과는 같은 시간축에 놓인다.
2. DeepTalk-ASD 가 얼굴마다 입 움직임과 소리가 맞는지 점수를 낸다. 점수가 3프레임 연속 기준을 넘으면 테두리를 켜고, 5프레임 연속 낮으면 끈다. 확신이 낮으면 아무도 표시하지 않는다.
3. 클로바 STT 가 보낸 자막 구간을 화자 구간과 맞춰 그 화자의 색을 붙인다. 두 사람이 0.5초 이상 겹쳐 말한 자막은 무색으로 둔다.
4. 인물 분할 모델로 몸 윤곽을 따서 바깥쪽에 네온 테두리를 그리고, 화면 아래에 자막을 쌓는다.
5. 두 노트북 중계에서는 화면을 1초 늦게 내보내, 늦게 도착한 판정과 자막을 발화 시점에 맞춘다.

---

## 폴더 구조

```
Glitter/
├── src/
│   ├── asd/          # DeepTalk-ASD 래퍼 · 패치 · 트랙 ID 승계
│   ├── stt/          # 클로바 스트리밍 STT 클라이언트
│   ├── pipeline/     # 입력 분배 · 점등 안정화 · 자막–화자 매칭 · 표시 지연
│   ├── ui/           # 인물 분할 · 네온 테두리 · 자막 패널
│   ├── relay/        # 두 노트북 중계 서버 · 브라우저 페이지 · 터널
│   └── voiceprint/   # 성문 실험 (제품 경로와 분리)
├── scripts/
│   ├── run_pipeline.py       # 전체 실행 (카메라 · 영상 파일 · 중계)
│   ├── start_room.command    # 중계 방 열기 (더블클릭)
│   ├── run_asd.py            # 화자 판정 단독 실행 · 평가용 CSV
│   ├── run_stt.py            # 자막 단독 실행
│   ├── play_neon_preview.py  # 저장 결과를 소리와 함께 재생
│   └── eval/                 # 평가 스크립트
├── tests/                    # 자동 테스트
├── config.yaml               # 튜닝값 (이 파일 한 곳에만 둔다)
├── requirements.txt
├── .env.example              # API 키 템플릿
└── LICENSE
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
# .env 의 CLOVA_STREAM_SECRET_KEY 에 키 입력 (이 파일은 git에 올라가지 않음)
```

클로바 키는 CLOVA Speech **스트리밍 도메인 → 설정 → 연동 정보 → Secret Key** 값이다. Client ID · Client Secret 과는 다르다.

### 설치가 막히면

| 증상 | 해결 |
|---|---|
| numpy 설치 실패 | Python 버전 확인 → 3.12로 venv 다시 생성 |
| pyaudio 설치 실패 | `CFLAGS="-I$(brew --prefix portaudio)/include" LDFLAGS="-L$(brew --prefix portaudio)/lib" pip install pyaudio` |
| 카메라 · 마이크 권한 오류 | 시스템 설정 → 개인정보 보호 및 보안 → 카메라 / 마이크에서 터미널 또는 VS Code 허용 |
| `INVALID_PROTOBUF` | 모델 경로가 잘못됨. `~/.cache/deeptalk_asd` 사용 (스크립트 기본값) |

---

## 실행

- `--no-stt` 를 붙이지 않으면 음성이 클로바로 전송되고 이용 요금이 발생한다.
- 결과(CSV · 자막 JSONL)는 `scripts/results/` 에 `--tag` 이름으로 저장되며 git 에 올라가지 않는다.

### 노트북 1대로 보기

```bash
# 모델 · 설정만 확인 (장치 · API 사용 안 함)
./.venv/bin/python scripts/run_pipeline.py --check

# 카메라 + 마이크 + 자막, 테두리 창 표시 (창에서 Q 또는 Esc, 터미널에서 Ctrl+C 로 종료)
./.venv/bin/python scripts/run_pipeline.py --show --duration 180
```

`--camera 0` 으로 카메라를 고른다. 마이크는 `--microphone 0` 처럼 번호로, 또는 `--microphone MacBook` 처럼 이름 일부로 고른다. 생략하면 시스템 기본 입력 장치를 쓴다.

### 두 노트북 중계

노트북과 떨어져 앉은 청각장애인 참가자는 타이핑하기 어렵다. 그래서 처리용 맥이 서버가 되어 화자 판정을 돌리고, 참가자 기기는 브라우저로 접속만 한다. 화상 통화처럼 각자 상대 화면을 크게, 내 화면을 작게 본다.

```bash
# 더블클릭으로 실행해도 된다. 서버가 뜨고 맥 브라우저에 호스트 페이지가 열린다
scripts/start_room.command

# 같은 동작을 터미널에서
./.venv/bin/python scripts/run_pipeline.py --relay

# 다른 Wi-Fi · LTE 기기도 입장 (맥에 brew install cloudflared 한 번 필요)
./.venv/bin/python scripts/run_pipeline.py --relay --tunnel
```

1. 호스트 페이지(`https://localhost:8765/host`)에서 방 이름과 PIN 을 정하고 [방 열기]를 누른다. 입장 주소와 QR 코드가 뜬다.
2. 참가자는 QR 이나 입장 주소로 들어와 PIN 을 넣고 역할을 고른다.
   - **글로 대화해요**: 청각장애인 쪽. 테두리와 자막이 합성된 영상을 보고 문장을 입력한다.
   - **말로 대화해요**: 말하는 쪽. 이 기기의 카메라와 마이크가 화자 판정 입력이 된다. 이 역할은 기기 1대만 들어온다. 말하는 사람이 여럿이면 그 노트북 앞에 같이 앉는다.
3. 끝낼 때는 호스트 페이지의 [방 닫기]를 누르거나 터미널에서 Ctrl+C.

네트워크 참고:

- 같은 Wi-Fi 에서는 입장 주소를 반드시 `https://` 로 연다. 자체 서명 인증서라 첫 접속에 경고가 한 번 뜨며, 고급 → 이동을 누르면 된다. 브라우저는 `http://` 에서 카메라를 켜지 않는다.
- 주소는 `https://<맥 이름>.local:8765/join` 형태로 찍힌다. 기기끼리 통신을 막는 망이면 폰 핫스팟에 함께 붙이거나 `--tunnel` 을 쓴다.
- `--tunnel` 은 Cloudflare 정식 인증서를 써서 경고가 없다. 대신 같은 Wi-Fi 보다 체감 지연이 0.3초쯤 늘어난다.
- 중계 모드는 화면을 1.0초 늦게 내보내 테두리와 자막을 발화 시점에 맞춘다. 끄려면 `--display-delay 0`.
- `--input mac` 을 주면 말하는 쪽 기기 대신 맥의 카메라와 마이크로 판정한다.

### 영상 파일 처리 · 평가

```bash
# 화자 판정만 돌려 평가용 CSV 를 만든다
./.venv/bin/python scripts/run_asd.py --source 영상.mp4 --tag t1_asd --headless

# 자막까지 포함한 전체 파이프라인을 영상 파일로 실행
./.venv/bin/python scripts/run_pipeline.py --source 영상.mp4 --tag t1 --show

# 저장된 결과를 원본 영상 위에 소리와 함께 재생 (Space 일시정지, A/D 이동, R 처음부터)
./.venv/bin/python scripts/play_neon_preview.py --source 영상.mp4 \
  --csv scripts/results/t1.csv --captions scripts/results/t1_captions.jsonl
```

- 정량 평가 CSV 는 `run_asd.py` 로만 만든다. `run_pipeline.py` 의 파일 모드는 실행마다 결과가 조금씩 달라 자막 연결과 화면 확인용으로만 쓴다.
- 미리보기 소리는 `ffplay` 가 있을 때 나온다. 소리가 영상과 어긋나면 `GLITTER_AUDIO_STARTUP_DELAY=0.3` 처럼 보정값(초)을 준다.

### 정확도 평가

```bash
# 사람이 단 구간 라벨과 예측 CSV 로 mAP · 오경보율 · 표시 지연을 계산 (결과는 scripts/results/<이름>_eval.json)
./.venv/bin/python scripts/eval/eval_session.py --pred scripts/results/t1_asd.csv \
  --labels data/labels/t1.csv --seats auto
```

- 라벨은 `t_start,t_end,speaker,note` 4열 CSV 다. 화자는 좌석 기호 A, B, C 로 적고, Audacity 라벨 내보내기(.txt)를 그대로 줘도 된다.
- `--seats auto` 는 예측 CSV 의 얼굴 위치로 화면 왼쪽부터 A, B, C 좌석을 만든다.
- 지표 정의는 `scripts/eval/eval_session.py` 머리말에 있다. 평가 영상은 저장소에 없고 사람이 단 라벨만 `data/labels/` 에 있다.

### 부분별 단독 실행

```bash
# 자막만 확인 (마이크 30초, 또는 16 kHz / mono / 16-bit WAV)
./.venv/bin/python scripts/run_stt.py --duration 30
./.venv/bin/python scripts/run_stt.py --source /절대/경로/sample.wav

# 장치 · API 없이 가짜 이벤트로 자막 매칭 · 점등 규칙 확인
./.venv/bin/python scripts/run_pipeline_demo.py

# 자동 테스트 (장치 · 네트워크는 모의 객체라 비용 없음)
./.venv/bin/python -m unittest discover -s tests
```

---

## 모듈 간 데이터 형식

`src/pipeline/events.py` 가 구현한다. 외부 라이브러리(DeepTalk-ASD · 클로바)의 형식은 각 래퍼 안에서만 다룬다.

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

시간은 세션 시작 기준 초다. `score` 는 확률이 아니라 모델의 원시 로짓이다.

---

## 라이선스

MIT License ([LICENSE](LICENSE)). 화자 판정 모델 DeepTalk-ASD 도 MIT 라이선스로 공개된 것을 학습 없이 그대로 쓴다.
