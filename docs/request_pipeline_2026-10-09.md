# 파이프라인 수정 요청 2 (상민 → 은찬, 2026-10-09)

AI 코딩 도구에 그대로 넣어도 되도록 썼다. 규칙은 `CLAUDE.md`. 오늘(10/9) 상민 환경 실측에서 나온 두 가지 결함이다. 둘 다 `scripts/run_pipeline.py` · `src/pipeline/core.py` 의 작은 수정이고, **1번은 중간 데모 전에 꼭 필요**하다.

## 실측 요약

- 아이폰 연속성 마이크(`'상민' 마이크`)는 `start_stream()` 에 **2.5~4.5초**가 걸린다(맥북 내장 마이크는 92ms). 현재 코드는 `origin = time.perf_counter()` 를 `mic.start_stream()` **앞에서** 잡으므로, 그동안 벽시계만 흐르고 오디오 샘플 시계는 0에서 시작 → 오디오 시간축이 세션 내내 2~4초 뒤처진다. 90초 실행에서 `[진행]` 로그가 "85.5초 / 음성 83.4초" 로 끝났고, 모든 SpeakerEvent 가 stabilizer 의 `stale_seconds 0.8` 규칙에 걸려 **테두리가 한 번도 켜지지 않았다**(CSV `is_speaking=1` 0행). 내장 마이크로 바꾸자 시계가 맞고 테두리가 켜졌다.
- `--microphone` 번호는 연결된 기기에 따라 매번 바뀐다(10/1 에는 내장 마이크가 1번, 10/9 에는 2번). 데모 현장에서 번호를 틀리면 1번 결함이 그대로 재현된다.
- 60초 실행에서 트랙 ID 가 **9개** 생겼다. 그중 5개는 1~33행짜리 순간 오검출인데 첫 이벤트에서 색을 받아 **45초에 6색이 소진**됐고, 이후 진짜 화자 트랙(11, 4)이 `color=None` 으로 켜지지 못했다.
- 캡처 해상도 1280×720 에서는 얼굴 폭 p50 188px(640×480 에선 56px, 64px 미만 71%), 트랙 2개, 점등 빈도 2.5배. `config.yaml live.camera_width/height` 는 상민이 1280×720 으로 바꿔 커밋했다.

## 작업 1. 오디오 시계 기준점을 마이크가 실제로 켜진 뒤로 (필수)

**요구** (`scripts/run_pipeline.py` `main()`)
- `mic.start_stream()` → 첫 `mic.read(frames)` 한 번(워밍업, 버림) → **그 다음에** `origin = time.perf_counter()`, `epoch_origin`, `adapter.set_origin(origin)`, `worker.start()`, 마이크 스레드 시작. 즉 샘플 시계 0 과 벽시계 origin 이 같은 순간이 되게 한다.
- `AudioFanout` 의 샘플 기반 시각은 그대로 둔다(STT 자막 시간축과 일치해야 함).
- 시작 직후 `[진행]` 첫 줄에서 "t초 / 음성 s초" 의 차이가 0.3초 이내여야 한다. 차이가 1초를 넘으면 경고 한 줄 출력(원인 추적용).

**완료 기준** 아이폰 마이크를 골라 실행해도 `[진행]` 의 경과 시간과 음성 초가 0.3초 이내로 맞는다. `test_live_pipeline.py` 에 "origin 이 첫 오디오 청크 시각과 같다" 는 테스트 1개 추가.

## 작업 2. 마이크를 번호가 아니라 이름·기본 장치로 선택 (필수)

**요구**
- `--microphone` 이 정수면 지금처럼 번호, 문자열이면 장치 이름 부분 일치(대소문자 무시, 예: `--microphone MacBook`). 생략하면 **시스템 기본 입력 장치**(`pa.get_default_input_device_info()`).
- 시작 시 `[마이크] 2: MacBook Air 마이크` 처럼 실제로 연 장치 이름을 한 줄 출력한다.
- 같은 이름이 둘 이상이면 첫 번째, 없으면 사용 가능한 입력 장치 목록을 출력하고 종료.
- `run_stt.py` 의 `--device` 도 같은 규칙이면 좋다(선택).

**완료 기준** `--microphone MacBook` 과 `--microphone` 생략 둘 다 내장 마이크를 연다. README 데모 명령에 반영.

## 작업 3. 색 배정을 "처음 점등될 때"로 미루고, 만료된 트랙의 색은 회수 (권장)

**요구** (`src/pipeline/core.py`)
- 지금은 `push_speaker` 에서 처음 본 track 마다 즉시 색을 배정한다. 이를 **stabilizer 가 그 track 을 처음 `active` 로 만들 때** 배정하도록 바꾼다. 순간 오검출 트랙은 점등되지 않으므로 색을 소모하지 않는다.
- stabilizer 가 `stale_seconds` 만료로 트랙을 제거하면 그 색을 팔레트에 돌려준다. 단 그 트랙 색의 자막이 아직 화면에 남아 있으면(`caption_seconds` 안) 자막이 사라질 때까지 보류한 뒤 회수한다(자막 색과 테두리 색이 어긋나지 않게).
- 같은 트랙이 만료 전에 다시 켜지면 같은 색 유지(현행과 동일).
- `pipeline.colors` 6색은 그대로.

**완료 기준** `test_pipeline.py` 에 (a) 점등되지 않은 트랙은 색을 받지 않는다 (b) 만료된 트랙 색이 새 트랙에 재사용된다 (c) 자막이 남아 있는 동안은 회수되지 않는다 — 3개 추가. 60초 웹캠 실행에서 `[화자 감지] color=None` 이 나오지 않는다.

## 하지 말 것

- `SpeakerEvent` / `CaptionEvent` / `DisplayState` 필드 변경 금지.
- `src/asd/`, `src/ui/`, `scripts/eval/` 수정 금지. 성능(프레임 드롭) 개선은 상민이 `pipeline_adapter.py` 에서 따로 한다.
- 튜닝값은 `config.yaml` 에만.

## 검증

```bash
source .venv/bin/activate && pip install -r requirements.txt
python -m unittest discover -s tests -p 'test_*.py'        # 74개 + 추가분
python scripts/run_pipeline.py --check --no-stt
python scripts/run_pipeline.py --duration 20 --no-stt --microphone MacBook   # [진행] 경과 vs 음성 차이 ≤ 0.3초
python scripts/run_pipeline.py --duration 60 --no-stt --show                   # color=None 없음, 테두리 점등 확인
```

끝나면 `docs/development_log.md` 에 기록하고 PR 로 올려 달라.
