#!/usr/bin/env bash
# Выкладка бота. Адрес сервера в репозиторий не попадает: HOST — алиас из ~/.ssh/config.
#   HOST=<алиас> ./deploy/deploy.sh setup   # первый раз
#   HOST=<алиас> ./deploy/deploy.sh         # обновить код и перезапустить
set -euo pipefail

: "${HOST:?укажи HOST — ssh-алиас сервера}"
MODE="${1:-update}"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_URL="$(git -C "$HERE" remote get-url origin)"

REMOTE_SCRIPT=gh-trends-remote.sh

# скрипт копируется отдельно, а не через stdin: иначе git и sudo внутри съедят его остаток
ssh "$HOST" "cat > ~/$REMOTE_SCRIPT" < "$HERE/remote.sh"
ssh -t "$HOST" "sudo bash ~/$REMOTE_SCRIPT '$MODE' '$REPO_URL'; status=\$?; rm -f ~/$REMOTE_SCRIPT; exit \$status"
