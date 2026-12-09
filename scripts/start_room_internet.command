#!/bin/zsh
# Glitter 방 열기 (외부에서도 참석) — 더블클릭 실행용. start_room.command 의 2번을 묻지 않고 바로 고른 것 (--tunnel).
cd "$(dirname "$0")/.." || exit 1
exec ./scripts/start_room.command --tunnel "$@"
