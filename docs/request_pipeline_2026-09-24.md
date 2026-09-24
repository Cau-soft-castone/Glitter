# 파이프라인 수정 요청 (상민 → 은찬, 2026-09-24)

AI 코딩 도구에 그대로 넣어도 되도록 썼다. 프로젝트 규칙은 `CLAUDE.md`, 결정 근거는 `docs/meeting_2026-09-22.md` 3-6·3-7, 저장 포맷은 `docs/data_formats.md`.

## 배경

- 9/22 미팅에서 **제품 경로를 `scripts/run_pipeline.py` 로 일원화**하고, **평가도 그 경로의 출력을 잰다**고 정했다.
- 그런데 지금 `run_pipeline.py` 는 (1) 웹캠만 받고 영상 파일을 못 읽어서 라벨과 시간을 맞출 수 없고, (2) 평가 스크립트가 읽는 예측 CSV 를 만들지 않는다. 그래서 `stabilizer.py` 의 점등 결과를 mAP·오경보율·지연으로 잴 방법이 없다.
- 9/22 에 판정 임계값을 `config.yaml asd` 절 한 곳으로 모았는데, 9/24 커밋의 `pipeline.display.on_threshold / off_threshold` 가 같은 뜻의 값을 다시 만들었다. 지금 자막 매칭은 0.4, 테두리는 0.5 를 쓴다.

아래 세 작업을 요청한다. 우선순위 순서다.

---

## 작업 1. `run_pipeline.py` 에 영상 파일 입력 추가

**요구**
- `--source <경로.mp4>` 옵션. 기본값은 지금처럼 웹캠(`--source webcam`).
- 파일 모드에서:
  - 오디오는 ffmpeg 로 16kHz mono int16 PCM 을 뽑아 `AudioFanout.feed()` 에 `live.audio_chunk_ms` 단위로 넣는다. (`scripts/run_asd.py` 의 `extract_audio` 와 같은 방식. 오디오 트랙이 없으면 "오디오 트랙이 없는 영상" 오류로 종료.)
  - 영상 프레임은 `cv2.VideoCapture` 로 읽고, **시간축은 미디어 초** (`frame_idx / fps`). `time.perf_counter()` 를 쓰지 않는다. 오디오 시간축도 샘플 수 기준이라 둘이 같은 축이 된다.
  - 실시간 대기 없이 처리해도 되지만, 어댑터·안정화기가 보는 `now` 는 항상 미디어 시간이어야 한다 (처리 속도에 따라 유지 시간이 달라지면 안 된다. `run_asd.py` 상단 "시간축 규약" 참고).
  - 파일 모드에서는 최신 프레임 대체(`submit_video` 의 드롭)를 **끄고 모든 프레임을 순서대로 처리**한다. 평가 재현성 때문이다. 웹캠 모드는 지금대로.
  - STT 는 `--no-stt` 가 아니면 파일 오디오를 그대로 CLOVA 에 보낸다 (`time_offset=0`). 요금이 드니 기본은 켜 두되 README 에 경고.
- `--duration` 은 파일 모드에서 무시하거나 "앞 N초만" 으로 해석. 어느 쪽이든 도움말에 적는다.

**완료 기준**
- 오디오가 있는 mp4 를 `--source` 로 주면 끝까지 처리되고 `[매칭]` 로그가 나온다.
- 같은 파일을 두 번 돌리면 CSV(작업 2)가 완전히 같다.

---

## 작업 2. 예측 CSV · fps · 자막 파일 출력

**요구**
- 옵션 `--tag <이름>` (기본 `session`), `--outdir` (기본 `scripts/results/`). 세 파일을 쓴다.

**(a) `{tag}.csv` — 예측 CSV.** `docs/data_formats.md` §1-A 의 14열과 **열 이름·순서·의미가 완전히 같아야** 한다. 헤더 있음. 한 프레임의 얼굴 하나가 한 행.

| 열 | 값 |
|---|---|
| `timestamp` | 파일: 미디어 초 (`frame_idx / fps`), 소수 3자리. 웹캠: epoch 초 |
| `frame_idx` | 프레임 번호 (0 또는 1 시작 중 하나로 고정하고 도움말에 적는다) |
| `track_id` | `FaceProfile.id` |
| `bbox_x` `bbox_y` `bbox_w` `bbox_h` | 얼굴 박스 정수 px |
| `is_speaking` | **그 프레임의 `DisplayState.active` 에 이 track 이 있으면 1, 아니면 0.** 즉 안정화기를 거친 "화면에 켜졌는가" |
| `confidence` | 이 track 의 마지막 `SpeakerEvent.score` (로짓). 아직 없으면 빈칸 |
| `fps` | 그 시점 처리 fps (최근 1초 프레임 수 등, 방식은 자유) |
| `speaking_level` | active 중 점수 최고 = `primary`, 나머지 active = `secondary`, 꺼짐 = 빈칸 |
| `yaw` `pitch` `roll` | `FaceProfile.head_pose` 소수 1자리. 어댑터가 `boxes` 에 넣을 때 같이 보관해 달라. 정 어려우면 빈칸 허용 |

- 얼굴이 검출된 프레임마다 **모든 얼굴** 행을 쓴다 (켜지지 않은 얼굴도). `asd.min_face_px` 미만 얼굴도 행은 쓰되 `is_speaking=0`.
- 프레임 루프 안에서 파일 I/O 는 `csv.writer.writerow` 정도만 (CLAUDE.md 성능 제약). 버퍼링은 기본 파일 버퍼로 충분.

**(b) `{tag}_fps.txt`** — 한 줄: `frames=N mean=.. min=.. max=.. p50=.. p05=..` (`run_asd.py` `FpsStats` 와 같은 형식).

**(c) `{tag}_captions.jsonl`** — 자막 한 개가 한 줄, `CaptionEvent` 그대로 `{"t_start":..,"t_end":..,"text":..}`. `--no-stt` 면 파일을 만들지 않는다.

**구현 위치 제안** `src/pipeline/recorder.py` 같은 작은 모듈에 CSV/JSONL 쓰기를 두고 `run_pipeline.py` 에서 호출. `run_asd.py` 는 건드리지 않는다 (상민 폴더, 평가 비교용으로 남긴다).

**완료 기준**
```bash
./.venv/bin/python scripts/run_pipeline.py --source data/eval/xxx.mp4 --tag xxx --no-stt
head -3 scripts/results/xxx.csv
# → timestamp,frame_idx,track_id,bbox_x,bbox_y,bbox_w,bbox_h,is_speaking,confidence,fps,speaking_level,yaw,pitch,roll
```
- 열 헤더가 위와 정확히 같다.
- `scripts/eval/eval_live_csv_map.py --csv scripts/results/xxx.csv ...` 가 열 이름 오류 없이 읽는다 (정답 CSV 가 없으면 `--gt-csv` 에 빈 파일을 줘서 파싱까지만 확인해도 된다).

---

## 작업 3. 테두리 임계값을 `asd` 절과 합치기

**요구**
- `config.yaml` 의 `pipeline.display.on_threshold`, `off_threshold` 를 **삭제**하고, `SpeakerStabilizer` 가 `asd.on_thr`, `asd.off_thr` 를 쓴다. (`core.py` 가 이미 `config['asd']['on_thr']` 를 읽고 있으니 같은 방식으로 `off_thr` 도 넘기면 된다.)
- `on_frames`, `off_frames`, `max_gap_seconds`, `stale_seconds` 는 표시 안정화 전용 값이므로 `pipeline.display` 에 그대로 둔다.
- 값은 일단 `asd` 절의 **on 0.4 / off 0.0** 을 쓴다. 근거: AVA 프레임 점수에서 F1 최대점 0.4, NOT_SPEAKING 중앙값 −0.5 (`docs/findings.md` §M.4). 튜닝이 필요하면 `asd` 절 값을 바꾸고 `docs/development_log.md` 에 근거를 적는다. `display` 에 임계값을 다시 만들지 않는다.
- `tests/test_stabilizer.py` 에서 0.5/0.3 을 직접 쓰는 곳은 `SpeakerStabilizer(settings)` 에 값을 명시해 넘기는 방식으로 유지하면 된다 (config 를 안 읽는 단위 테스트는 그대로).
- `README.md` "화자 표시 안정화" 절의 `pipeline.display.on_threshold` 언급을 `asd.on_thr` 로 고친다.

**완료 기준**
- `grep -rn "on_threshold\|off_threshold" config.yaml src scripts README.md` 결과가 테스트 파일 외에는 없다.
- 자막 매칭과 테두리 점등이 같은 `asd.on_thr` 를 읽는다.

---

## 하지 말 것 (CLAUDE.md)

- `SpeakerEvent` / `CaptionEvent` / `DisplayState` 필드 변경 금지. 바꾸면 README 와 함께 `BREAKING:` 커밋.
- `src/asd/asd_patches.py`, `scripts/run_asd.py`, `scripts/eval/` 수정 금지 (상민 폴더). `src/asd/pipeline_adapter.py` 는 9/22 결정으로 상민 관리지만, 작업 2 의 head_pose 보관처럼 **작은 추가는 해도 된다**. 커밋 메시지에 어댑터를 건드렸다고 적어 달라.
- 프레임 루프 안에서 네트워크·모델 재로딩 금지.
- `requirements.txt` 핀 변경 금지. 새 의존성 없이 가능해야 한다 (ffmpeg 는 이미 사용 중).

## 검증

```bash
source .venv/bin/activate
python -m unittest discover -s tests -p 'test_*.py'      # 기존 36개 + 추가분
python scripts/run_pipeline.py --check --no-stt          # 모델·설정 로딩
python scripts/run_pipeline.py --source <오디오 있는 mp4> --tag t1 --no-stt
python scripts/run_pipeline.py --source <같은 mp4> --tag t2 --no-stt
diff scripts/results/t1.csv scripts/results/t2.csv        # 같아야 함 (재현성)
```

끝나면 `docs/development_log.md` 에 기록하고 상민에게 알려 달라. 상민은 그 CSV 로 변환기 + `eval_session.py` 를 붙인다.
