# 중간 데모 체크리스트

중간 데모에서는 성능 수치보다 입력부터 화면 표시와 결과 저장까지 한 번에 동작하는지 확인한다.

## 시작 전

- 프로젝트 루트에서 실행한다.
- `.venv`를 사용한다.
- `.env`에 `CLOVA_STREAM_SECRET_KEY`가 설정되어 있는지 확인한다.
- VS Code 또는 터미널의 카메라·마이크 권한을 확인한다.
- 결과가 덮어쓰이지 않도록 매번 다른 `--tag`를 사용한다.

```bash
cd "/Users/evan2486/Documents/Capstone(1)/Glitter"
source .venv/bin/activate
git switch demo-readiness
git pull --ff-only
./.venv/bin/python scripts/run_pipeline.py --check --no-stt
```

## 녹화 영상으로 먼저 확인

화면 없이 결과를 생성하면 분석 중 화면 렉의 영향을 받지 않는다.

```bash
./.venv/bin/python scripts/run_pipeline.py \
  --source "/절대경로/테스트영상.mov" \
  --duration 30 \
  --tag demo_video
```

확인할 파일:

- `scripts/results/demo_video.csv`: 프레임별 얼굴·점등 상태
- `scripts/results/demo_video_captions.jsonl`: CLOVA 자막
- `scripts/results/demo_video_fps.txt`: 참고용 처리 통계

원본 소리와 결과 화면을 함께 재생한다.

```bash
./.venv/bin/python scripts/play_neon_preview.py \
  --source "/절대경로/테스트영상.mov" \
  --csv scripts/results/demo_video.csv \
  --captions scripts/results/demo_video_captions.jsonl
```

조작: `Space` 일시정지·재생, `A/D` 구간 이동, `R` 처음부터, `Q` 또는 `Esc` 종료.

## 실제 카메라 데모

```bash
./.venv/bin/python scripts/run_pipeline.py \
  --duration 180 \
  --show \
  --tag demo_camera
```

순서대로 확인한다.

1. 한 사람이 말할 때 해당 사람의 테두리가 켜지는가.
2. 말을 멈추면 테두리가 바로 깜빡이지 않고 잠시 뒤 꺼지는가.
3. 다음 사람이 말하면 테두리가 이동하는가.
4. 자막이 나오고 테두리 색과 자막 색이 연결되는가.
5. 두 사람이 동시에 말할 때 자막이 특정 색으로 잘못 고정되지 않는가.
6. `Q` 또는 `Esc`로 종료한 뒤 결과 파일이 생성되는가.

## 기록할 것

| 항목 | 기록 내용 |
|---|---|
| 영상/실행 태그 | 사용한 영상 또는 `demo_camera` |
| 정상 여부 | 화면, 테두리, 자막, 종료·저장 |
| 무색 구간 | 시각과 상황 |
| 잘못된 화자 | 시각, 화면의 사람, 표시된 track_id |
| 자막 오류 | 누락, 지연, 잘못된 색 |
| 연결 오류 | CLOVA 중단·재연결 여부 |

이번 데모에서는 FPS, mAP, 오경보율, 500ms 지연 목표를 판정하지 않는다. 해당 수치는 데모 영상을 정답 라벨과 함께 준비한 뒤 별도 측정한다.
