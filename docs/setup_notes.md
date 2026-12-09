# setup_notes.md — DeepTalk-ASD 설치 기록

- **작성일**: 2026-09-08
- **대상**: task_asd_feasibility_check.md Task 1
- **결론**: 1순위 DeepTalk-ASD **설치·실행 성공**. LASER/TalkNet 로 전환할 필요 없음.

## 검증 환경

| 항목 | 값 |
|---|---|
| 기기 | Apple **M5** (10코어: 성능 4 + 효율 6) |
| RAM | 24 GB |
| OS | macOS 26.6.2 (Darwin 25.6.0) |
| 가속 | **CPU 전용** (CPUExecutionProvider). GPU/CoreML 미사용 |

## 실제로 확인한 것 (문헌 아님, 실측)

- [x] `pip install deeptalk-asd` → **0.3.1 설치 성공**
- [x] PyPI/GitHub 실존 확인: PyPI `deeptalk-asd` 0.3.1, repo `github.com/huyyxy/DeepTalk-ASD` (HTTP 200)
- [x] 모듈 구조가 지시서와 일치: FaceDetector(InspireFace) / TurnDetector(Silero VAD) / SpeakerDetector(LR-ASD ONNX + WeSpeaker 성문)
- [x] 실시간 카메라 데모 존재: `demo/realtime_asd_demo.py` (+ 오프라인 `demo/video_asd_demo.py`)
- [x] 모델 자동 다운로드 정상 (첫 실행 네트워크): GitHub Release v0.2.1 에서 **6개 모델 46.7MB**, SHA256 검증까지 통과
- [x] ASD 인스턴스 생성 → 모든 ONNX 세션 로드 성공
- [x] 번들 `demo/demo.mp4` 로 **end-to-end 화자 판정 실제 동작 확인**

## ⚠️ 반드시 알아야 할 함정 (막힌 지점 → 해결)

### 1. Python 3.14 에서는 설치 불가 → Python 3.12 필요 (가장 중요)
- 시스템 기본이 Python **3.14** 였는데, 이 패키지는 `numpy==1.26.4` 를 **고정**한다.
  numpy 1.26.4 는 cp314 휠이 없어 3.14 에서 설치가 깨진다.
- **해결**: `brew install python@3.12` 로 3.12 가상환경 생성 후 설치.
```bash
brew install python@3.12
/opt/homebrew/opt/python@3.12/bin/python3.12 -m venv asd-venv
source asd-venv/bin/activate
pip install deeptalk-asd
```

### 2. repo 의 `weights/` 폴더는 git-lfs 포인터라 그대로 쓰면 깨진다
- `git clone` 만 하면 `weights/*.onnx` 가 **131바이트 LFS 포인터**다.
  데모 스크립트는 기본 `model_dir` 을 `<repo>/weights` 로 잡기 때문에
  `INVALID_PROTOBUF : Protobuf parsing failed` 로 죽는다.
- **해결 (둘 중 하나)**:
  - (권장) 자동 다운로드 캐시를 쓴다: `python -m deeptalk_asd download-models` →
    데모에 `--model-dir ~/.cache/deeptalk_asd --voiceprint-model-name wespeaker_zh_cnceleb_resnet34.onnx`
  - 또는 repo 에서 `git lfs pull`
- 우리 래퍼 `run_asd.py` 는 기본값을 캐시로 잡아 이 함정을 회피한다.

### 3. 마이크(웹캠 라이브)용 PyAudio → portaudio 선설치 필요
```bash
brew install portaudio
CFLAGS="-I$(brew --prefix portaudio)/include" \
LDFLAGS="-L$(brew --prefix portaudio)/lib" pip install pyaudio
```

### 4. 오프라인 비디오 처리는 ffmpeg 필요
- `video_asd_demo.py` 와 우리 `run_asd.py --source *.mp4` 는 ffmpeg 로 오디오를 추출한다.
```bash
brew install ffmpeg
```

### 5. macOS 카메라/마이크 권한
- 라이브 웹캠 실행 시 **터미널(또는 실행 앱)** 에 카메라·마이크 권한을 줘야 한다.
  시스템 설정 > 개인정보 보호 및 보안 > 카메라 / 마이크.

### 6. 아이폰 핫스팟(IPv6 전용망)에서 CLOVA `UNAVAILABLE` → gRPC 리졸버를 native 로
- 11/6 실측. SKT 아이폰 핫스팟은 IPv6 전용망이라 Mac 의 IPv4 주소가 `192.0.0.2`(내부 변환용) 로 뜬다. 브라우저·`nc` 는 되는데
  CLOVA 만 `CLOVA 자동 재연결에 실패했습니다(UNAVAILABLE)` 로 죽는다. gRPC 기본 DNS 리졸버(c-ares)가 macOS 의 NAT64 변환을 건너뛰기 때문.
- **해결**: 환경변수 `GRPC_DNS_RESOLVER=native`. `grpc` 를 import 하기 **전에** 있어야 해서 `.env` 로는 안 되고,
  `scripts/run_pipeline.py` · `scripts/run_stt.py` 맨 위에서 `os.environ.setdefault` 로 넣어 두었다. STT 를 쓰는 새 스크립트도 같은 줄이 필요하다.
- 같은 망에서 두 노트북 중계(`--relay`)는 `.local` 주소로 접속한다. 숫자 IPv4 는 안 뜬다 (README "두 노트북 중계").

### 7. 다른 Wi-Fi·LTE 기기가 방에 못 들어옴 → `--tunnel` (cloudflared)
- 중계 주소는 사설 IP 라 같은 망에서만 열린다. 다른 인터넷에서 받으려면 맥에 `brew install cloudflared` 뒤 `--relay --tunnel`.
  참가 기기는 설치 없음. `cloudflared 가 없습니다` 로 끝나면 설치가 안 된 것. 터미널 PATH 에 brew 가 없어도 `/opt/homebrew/bin` 을 직접 찾는다.
- `45초 안에 공개 주소를 받지 못했습니다` → 맥의 인터넷(외부) 연결 확인. 학교 Wi-Fi 에서 Cloudflare 가 막히는지는 미확인.

## 처음부터 재현하는 전체 절차

```bash
# 1) 시스템 의존성
brew install python@3.12 portaudio ffmpeg

# 2) 가상환경 + 패키지
/opt/homebrew/opt/python@3.12/bin/python3.12 -m venv asd-venv
source asd-venv/bin/activate
pip install --upgrade pip
pip install deeptalk-asd
CFLAGS="-I$(brew --prefix portaudio)/include" \
LDFLAGS="-L$(brew --prefix portaudio)/lib" pip install pyaudio   # 웹캠용

# 3) 모델 사전 다운로드(선택, 첫 실행 시 자동 다운로드됨)
python -m deeptalk_asd download-models
python -m deeptalk_asd info      # 46.7MB 캐시 확인

# 4) 오프라인 동작 확인 (사람/웹캠 불필요)
python run_asd.py --source <repo>/demo/demo.mp4 --tag offline_demo

# 5) 라이브 다인 테스트 (팀원 동의 후)
python run_asd.py --source webcam --duration 180 --tag session1
```

## 설치된 주요 버전
deeptalk-asd 0.3.1 · numpy 1.26.4 · onnxruntime 1.29.0 · inspireface 1.2.3.post5 ·
sherpa-onnx 1.13.7 · opencv-python 4.11.0.86 · pyaudio 0.2.14 · Python 3.12.14

## UI 인물 분할 모델

`run_pipeline.py --show`를 처음 실행하면 UI 초기화 단계에서 OpenCV Zoo의
PP-HumanSeg 모델을 `~/.cache/glitter/`에 다운로드한다. 프레임 루프 중에는
다운로드하거나 모델을 다시 로드하지 않는다.

- 파일: `human_segmentation_pphumanseg_2023mar.onnx`
- 공식 raw URL: <https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/human_segmentation_pphumanseg/human_segmentation_pphumanseg_2023mar.onnx>
- SHA256: `552d8a984054e59b5d773d24b9b12022b22046ceb2bbc4c9aaeaceb36a9ddf24`
- 라이선스: OpenCV Zoo 해당 모델 디렉터리 Apache-2.0
- 공식 README: <https://github.com/opencv/opencv_zoo/tree/main/models/human_segmentation_pphumanseg>

다운로드는 임시 파일에 기록하고 SHA256 검증을 통과한 경우에만 atomic replace한다.
검증 실패 시 `.part` 파일을 정리하고 기존 캐시는 보존한다.
