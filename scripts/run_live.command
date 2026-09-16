#!/bin/bash
# run_live.command — 더블클릭하면 웹캠 라이브 ASD 실행
# (Finder 에서 더블클릭하거나, 터미널에서 ./run_live.command 로 실행)

HERE="$(cd "$(dirname "$0")" && pwd)"
# 가상환경: asd/asd-venv (setup_notes.md 절차로 생성). 환경변수 ASD_VENV 로 덮어쓸 수 있다.
VENV="${ASD_VENV:-$HERE/../asd-venv}"

echo "================================================"
echo " DeepTalk-ASD 라이브 웹캠 테스트"
echo "================================================"
echo " - 창이 뜨면: 말하는 사람에게 초록 테두리가 뜹니다"
echo " - 종료: 창을 클릭하고 q 또는 ESC"
echo " - 처음 실행 시 카메라/마이크 권한 허용을 물어봅니다 → 허용"
echo "------------------------------------------------"

if [ ! -d "$VENV" ]; then
  echo "[에러] 가상환경이 없습니다: $VENV"
  echo "       setup_notes.md 의 절차로 만드세요:"
  echo "         brew install python@3.12 portaudio ffmpeg"
  echo "         /opt/homebrew/opt/python@3.12/bin/python3.12 -m venv $HERE/../asd-venv"
  echo "         source $HERE/../asd-venv/bin/activate && pip install deeptalk-asd pyaudio"
  read -n1 -r -p "엔터를 누르면 닫힙니다..."
  exit 1
fi

source "$VENV/bin/activate"
export PATH="/opt/homebrew/bin:$PATH"

TAG="live_$(date +%H%M%S)"
echo "[실행] 결과는 results/$TAG.csv / $TAG.mp4 로 저장됩니다"
echo ""

python "$HERE/run_asd.py" --source webcam --tag "$TAG"

echo ""
echo "[완료] results 폴더를 확인하세요."
read -n1 -r -p "엔터를 누르면 이 창이 닫힙니다..."
