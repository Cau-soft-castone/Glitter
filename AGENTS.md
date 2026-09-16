# CLAUDE.md

Glitter — 청각장애인용 실시간 화자 시각 강조 시스템 (캡스톤디자인 7조).
토론 영상에서 현재 화자를 찾아 테두리를 빛나게 하고, 자막을 그 화자 색으로 연결한다.
전체 맥락은 `README.md`, 설치 함정은 `docs/setup_notes.md`.

제안서 요약: @docs/proposal.md
FR-xx / NFR-xx 같은 요구사항 ID, "4.4절 설계 원칙", "7.x 도전과제" 는 이 파일 기준이다.
원문이 필요하면 `docs/제안서.pdf` 를 읽는다.

## 절대 하지 말 것

- **DeepTalk-ASD 원본 수정 금지.** `.venv/lib/.../site-packages/deeptalk_asd/` 는 건드리지 않는다. 동작을 바꾸려면 `src/asd/asd_patches.py` 에서 몽키패치한다. 이유: pip 재설치 시 날아가고 팀원과 동기화 불가.
- **API 키·비밀값 코드에 쓰지 않는다.** `.env` + `python-dotenv` 로만 읽는다. `.env` 는 gitignore 대상이고 `.env.example` 에는 키 이름만 둔다.
- **`requirements.txt` 버전을 임의로 올리지 않는다.** `deeptalk-asd==0.3.1` 은 `numpy==1.26.4` 를 고정하며, Python은 **3.12** 만 동작한다. 새 패키지가 필요하면 추가만 하고 기존 핀은 유지한다.
- **GPU·torch·tensorflow 의존성 추가 금지.** CPU 전용(onnxruntime)이 프로젝트 요구사항(NFR-04, NFR-06)이다.
- **영상·모델·실행 결과를 커밋하지 않는다.** `data/`, `*.mp4`, `*.onnx`, `scripts/results/` 는 gitignore 대상. 새 결과 폴더를 만들면 gitignore에 먼저 추가한다.
- **`main` 에 force push 금지.** 히스토리 재작성이 필요하면 팀에 먼저 말한다.

## 담당 폴더 — 남의 폴더는 수정 전에 확인

| 폴더 | 담당 | 내용 |
|---|---|---|
| `src/asd/` | 상민 | DeepTalk-ASD 래퍼 · 패치 · 임계값 |
| `src/stt/`, `src/pipeline/` | 은찬 | 클로바 STT · 시간 정합 · 안정화 · 동시 발화 |
| `src/ui/` | 주원 | 테두리 발광 · 자막 패널 · 합성 |
| `scripts/eval/` | 상민 | mAP · 오경보율 측정 |

다른 사람 폴더의 파일을 고쳐야 하면, 고치기 전에 이유를 설명하고 사용자 확인을 받는다.

## 모듈 경계 — 외부 형식은 래퍼 안에 가둔다

- DeepTalk-ASD 반환값과 클로바 STT 응답 JSON은 각각 `src/asd/`, `src/stt/` **안에서만** 다룬다.
- 그 바깥으로는 README "모듈 간 데이터 형식"의 `SpeakerEvent` / `CaptionEvent` / `DisplayState` 만 흘린다.
- 이 세 형식의 필드를 바꾸면 README 해당 절을 같이 고치고, 커밋 메시지에 `BREAKING:` 을 붙인다. 다른 팀원 코드가 깨진다.

## 표시 설계 원칙 (제안서 4.4절 — UI·파이프라인 로직에 반영)

- **확신이 낮으면 아무도 표시하지 않는다.** 점수가 임계값 미만이면 `active` 는 빈 리스트. 엉뚱한 사람을 켜는 것이 아무도 안 켜는 것보다 나쁘다.
- **깜빡이지 않는다.** 점등·소등 전환에 히스테리시스(N프레임 연속 초과 / M프레임 연속 미달)를 둔다. 프레임 단위로 바로 토글하지 않는다.
- **동시 발화 구간 자막은 `color=None`.** 특정 화자 색을 붙이지 않는다.
- **테두리는 얼굴을 가리지 않는다.** bbox 바깥쪽으로만 그린다.
- 임계값·프레임 수 같은 튜닝 값은 코드에 박지 말고 `config.yaml` (없으면 만들어서) 한 곳에 둔다.

## 성능 제약

- 목표: 6인·고해상도 입력에서 **CPU 30fps 이상**, 표시 지연 **500ms 이하**.
- 프레임 루프 안에서 파일 I/O, 네트워크 호출, 모델 재로딩을 하지 않는다. STT 호출은 별도 스레드/비동기로.
- 성능에 영향 주는 변경 후에는 `python scripts/run_asd.py --source <데모영상> --tag <태그>` 로 fps 통계를 찍어 이전 값과 비교한다.

## 작업 방식

- 실행은 항상 `.venv` 활성화 상태에서. 시스템 Python(3.14)에서는 설치 자체가 안 된다.
- 코드를 바꿨으면 **실행해서 확인한 뒤** 커밋한다. 돌려보지 않은 코드는 커밋하지 않는다.
- 파일 3개 이상 건드리는 리팩터링, 새 의존성 추가, 폴더 구조 변경은 먼저 계획을 설명하고 확인받는다.
- 커밋 메시지: `feat:` `fix:` `perf:` `docs:` `chore:` 접두어 + 한국어 한 줄.
- 주석·문서·커밋 메시지는 한국어. 코드 식별자는 영어.
- 이 프로젝트는 연구가 아니라 **동작하는 프로토타입**이 목표다. 논문급 개선보다 데모에서 안정적으로 도는 것을 우선한다.

## 자주 밟는 함정 (docs/setup_notes.md 요약)

- `INVALID_PROTOBUF` → 모델 경로가 repo의 LFS 포인터를 가리킴. `~/.cache/deeptalk_asd` 를 쓴다.
- `ModuleNotFoundError: asd_patches` → 스크립트가 `src/asd` 를 sys.path에 넣는지 확인.
- pyaudio 빌드 실패 → `brew install portaudio` 후 CFLAGS/LDFLAGS 지정 설치.
- 웹캠 검은 화면 → macOS 카메라·마이크 권한(터미널 앱).
