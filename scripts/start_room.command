#!/bin/zsh
# Glitter 방 열기 — 더블클릭 실행용. 처리용 맥에서 이 파일을 실행하면 서버가 뜨고 브라우저에 호스트 페이지가 열린다.
# 호스트 페이지에서 방 이름·PIN 을 정해 시작하면 카메라·마이크가 켜진다. 다른 기기는 QR/주소로 들어와 PIN 입력.
# 시작할 때 참가 범위를 묻는다: 1) 같은 Wi-Fi 만 (기본)  2) 외부에서도 참석 (--tunnel, Cloudflare 공개 주소. 맥에 cloudflared 필요)
# 표시 지연은 config pipeline.display_delay_s(1.0) 가 자동 적용된다. 추가 옵션은 그대로 전달: ./scripts/start_room.command --display-delay 0 --microphone MacBook
# --tunnel 을 직접 주거나 start_room_internet.command 로 실행하면 묻지 않는다.
cd "$(dirname "$0")/.." || exit 1
if [ ! -x ./.venv/bin/python ]; then
  echo ".venv 가 없습니다. README 설치 절차를 먼저 따르세요."; read -r "?Enter 로 닫기"; exit 1
fi
extra=()
if [[ " $* " != *" --tunnel "* ]]; then
  echo "참가하는 기기가 어디에 있나요?"
  echo "  1) 같은 Wi-Fi 에 있어요 (기본. Enter)"
  echo "  2) 외부(다른 Wi-Fi·LTE)에서도 참석해요 — 인터넷 공개 주소를 받아요 (20~30초, 지연 +0.3초)"
  read -r "choice?번호: "
  if [[ "$choice" == "2" ]]; then
    if ! command -v cloudflared >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/cloudflared ]; then
      echo "cloudflared 가 없습니다. 터미널에서 brew install cloudflared 를 먼저 하세요."; read -r "?Enter 로 닫기"; exit 1
    fi
    extra=(--tunnel)
  fi
fi
./.venv/bin/python scripts/run_pipeline.py --relay --tag "room_$(date +%m%d_%H%M)" "${extra[@]}" "$@"
echo; read -r "?종료되었습니다. Enter 로 창을 닫으세요."
