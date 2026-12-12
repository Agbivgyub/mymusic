#!/usr/bin/env bash
# Установка ярлыка MyMusic для Arch Linux (и других freedesktop-систем).
#
#   ./desktop/install.sh                                   установить
#   ./desktop/install.sh --server http://192.168.1.50:8765 установить и прописать сервер
#   ./desktop/install.sh --uninstall                        удалить ярлык и команду
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor/scalable/apps"
CONFIG_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/mymusic"
DESKTOP_FILE="${APPS_DIR}/mymusic.desktop"

refresh_caches() {
  command -v update-desktop-database >/dev/null 2>&1 \
    && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 \
    && gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor" >/dev/null 2>&1 || true
}

usage() {
  sed -n '2,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

WRITE_SERVER=""
ACTION="install"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --uninstall)
      ACTION="uninstall"
      ;;
    --server)
      if [[ $# -lt 2 ]]; then
        echo "После --server нужен адрес, например http://192.168.1.50:8765" >&2
        exit 2
      fi
      WRITE_SERVER="$2"
      shift
      ;;
    --server=*)
      WRITE_SERVER="${1#*=}"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Неизвестный параметр: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

if [[ "$ACTION" == "uninstall" ]]; then
  rm -f "$DESKTOP_FILE" "${APPS_DIR}/mymusic-desktop.desktop" \
        "${BIN_DIR}/mymusic-desktop" "${ICON_DIR}/mymusic.svg"
  refresh_caches
  echo "MyMusic: ярлык удалён."
  echo "Скачанные треки остались в ${XDG_DATA_HOME:-${HOME}/.local/share}/mymusic."
  echo "Настройки остались в ${CONFIG_DIR}/desktop.json."
  exit 0
fi

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"

# Адрес проверяем до установки ярлыка, чтобы опечатка не оставляла
# полуустановленное приложение.
saved_server=""
if [[ -n "$WRITE_SERVER" ]]; then
  mkdir -p "$CONFIG_DIR"
  saved_server="$(python3 - "$CONFIG_DIR/desktop.json" "$WRITE_SERVER" <<'PY'
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

path = Path(sys.argv[1])
value = sys.argv[2].strip()
if "://" not in value:
    value = "http://" + value
parsed = urlparse(value)
if parsed.scheme not in ("http", "https") or not parsed.netloc:
    raise SystemExit("Некорректный адрес сервера: " + sys.argv[2])
value = value.rstrip("/")

data = {}
try:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        data = raw
except (OSError, ValueError):
    data = {}
data["server"] = value
temp = path.with_suffix(".tmp")
temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
os.replace(temp, path)
print(value)
PY
)"
fi

# Старое имя ярлыка из первых версий — чтобы в меню не было двух MyMusic.
rm -f "${APPS_DIR}/mymusic-desktop.desktop"

ln -sf "${ROOT}/desktop/mymusic-desktop" "${BIN_DIR}/mymusic-desktop"
chmod +x "${ROOT}/desktop/mymusic-desktop"
install -m 644 "${ROOT}/desktop/mymusic.svg" "${ICON_DIR}/mymusic.svg"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=MyMusic
GenericName=Music Player
Comment=Музыка с домашнего сервера и офлайн-плеер
Exec="${BIN_DIR}/mymusic-desktop"
Icon=mymusic
Terminal=false
Categories=AudioVideo;Audio;Player;
StartupNotify=true
StartupWMClass=mymusic
Keywords=music;player;audio;mymusic;
EOF
chmod +x "$DESKTOP_FILE"
refresh_caches

if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$DESKTOP_FILE" || true
fi

# Проверяем, из чего клиент будет рисовать окно. Без GTK/WebKit он
# откроется в браузере, но лучше сразу подсказать пакет.
if ! python3 - "$ROOT" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
try:
    from mymusic import desktop_app
    stack = desktop_app._stack()
except Exception:
    stack = None
raise SystemExit(0 if stack is not None else 1)
PY
then
  echo
  echo "MyMusic: не найдены GTK и WebKitGTK — пока будет открываться браузер."
  echo "Для отдельного окна установите:"
  echo "  sudo pacman -S --needed webkit2gtk-4.1 python-gobject"
  echo "  (или webkitgtk-6.0 для GTK4)"
fi

echo "MyMusic: установлено."
echo "  Команда:  ${BIN_DIR}/mymusic-desktop"
echo "  Ярлык:    ${DESKTOP_FILE}"
echo "  Иконка:   ${ICON_DIR}/mymusic.svg"
if [[ -n "$saved_server" ]]; then
  echo "  Сервер:   ${saved_server}"
fi
echo
echo "Запустите MyMusic из меню приложений или командой:"
echo "  ${BIN_DIR}/mymusic-desktop"
echo
if [[ -z "$saved_server" ]]; then
  echo "При первом запуске укажите адрес сервера MyMusic на другом компьютере"
  echo "или запустите установщик с параметром --server http://IP:8765."
  echo
fi
echo "Если ${BIN_DIR} не входит в PATH, добавьте его в ~/.bashrc или ~/.zshrc:"
echo "  export PATH=\"\$HOME/.local/bin:\$PATH\""
