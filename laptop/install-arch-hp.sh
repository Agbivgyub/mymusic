#!/usr/bin/env bash
# Установка десктоп-клиента MyMusic на ноуте с Arch Linux (например, arch-hp).
#
#   ./laptop/install-arch-hp.sh [АДРЕС_СЕРВЕРА]
#
# Адрес сервера по умолчанию — эта машина по Tailscale.
# Запускать НА НОУТЕ из корня проекта MyMusic (или через deploy-to-arch-hp.sh).
set -euo pipefail

SERVER="${1:-${MYMUSIC_SERVER:-http://100.117.233.120:8765}}"
SERVER="${SERVER%/}"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "== MyMusic для ноута =="
echo "Проект:  ${ROOT}"
echo "Сервер:  ${SERVER}"
echo

# --- Зависимости (Arch Linux и производные: CachyOS, Manjaro) ---------------
if command -v pacman >/dev/null 2>&1; then
  echo "Устанавливаю GTK + WebKitGTK (нужны для окна приложения)..."
  sudo pacman -S --needed webkit2gtk-4.1 python-gobject python
  # GTK4-вариант, если есть в репозиториях — клиент сам выберет нужный стек.
  sudo pacman -S --needed webkitgtk-6.0 2>/dev/null || true
else
  echo "pacman не найден. Убедитесь, что стоят python3, GTK/WebKitGTK:"
  echo "  webkit2gtk-4.1 python-gobject  (или webkitgtk-6.0)"
fi

command -v python3 >/dev/null 2>&1 || { echo "Нужен python3." >&2; exit 1; }

# --- Проверка Tailscale -----------------------------------------------------
if command -v tailscale >/dev/null 2>&1; then
  if ! tailscale status >/dev/null 2>&1; then
    echo "Tailscale установлен, но не подключён. Выполните: sudo tailscale up"
  fi
else
  echo "Tailscale не найден. Для доступа к серверу по 100.x.x.x установите:"
  echo "  sudo pacman -S --needed tailscale && sudo systemctl enable --now tailscaled && sudo tailscale up"
fi

# --- Проверка доступности сервера ------------------------------------------
echo
echo "Проверяю связь с сервером..."
if command -v curl >/dev/null 2>&1; then
  if curl -fsS -m 5 "${SERVER}/api/auth/status" >/dev/null 2>&1; then
    echo "Сервер отвечает."
  else
    echo "ВНИМАНИЕ: сервер ${SERVER} сейчас не отвечает."
    echo "На компьютере с фонотекой запустите: MYMUSIC_HOST=0.0.0.0 ./run.sh"
    echo "(установка клиента продолжится, адрес сохранится)."
  fi
fi

# --- Установка ярлыка и настройка адреса ------------------------------------
echo
bash "${ROOT}/desktop/install.sh" --server "${SERVER}"

echo
echo "== Готово =="
echo "Запуск: ~/.local/bin/mymusic-desktop  (или ярлык MyMusic в меню)"
echo "Сменить сервер: ~/.config/mymusic/desktop.json  или  --server АДРЕС"
