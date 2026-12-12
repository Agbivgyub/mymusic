#!/usr/bin/env bash
# Раскатать проект на ноут и установить десктоп-клиент по Tailscale-SSH.
#
# Запускать НА ЭТОМ компьютере (где исходники и работающий сервер):
#   ./laptop/deploy-to-arch-hp.sh [arch-hp] [АДРЕС_СЕРВЕРА]
#
# Нужен SSH по ключу к ноуту. Если ещё не настроен:
#   [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
#   ssh-copy-id arch-hp
set -euo pipefail

HOST="${1:-arch-hp}"
SERVER="${2:-${MYMUSIC_SERVER:-http://100.117.233.120:8765}}"
SERVER="${SERVER%/}"
REMOTE_DIR="${REMOTE_DIR:-MyMusic}"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

command -v rsync >/dev/null 2>&1 || { echo "Нужен rsync." >&2; exit 1; }

echo "Проверяю SSH-доступ к ${HOST}..."
if ! ssh -o BatchMode=yes -o ConnectTimeout=5 "${HOST}" true 2>/dev/null; then
  echo "SSH по ключу к ${HOST} недоступен." >&2
  echo "Настройте доступ и повторите:" >&2
  echo "  [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519" >&2
  echo "  ssh-copy-id ${HOST}" >&2
  exit 1
fi

echo "Копирую проект на ${HOST}:~/${REMOTE_DIR} ..."
rsync -az \
  --exclude '.git' \
  --exclude 'data' \
  --exclude '__pycache__' \
  --exclude '*.pyc' \
  --exclude 'android' \
  --exclude 'gesture' \
  "${ROOT}/" "${HOST}:${REMOTE_DIR}/"

echo "Устанавливаю клиент на ноуте (сервер ${SERVER})..."
ssh "${HOST}" "bash ~/${REMOTE_DIR}/laptop/install-arch-hp.sh '${SERVER}'"

echo
echo "== Готово =="
echo "На ноуте ${HOST}: ~/.local/bin/mymusic-desktop или ярлык MyMusic."
