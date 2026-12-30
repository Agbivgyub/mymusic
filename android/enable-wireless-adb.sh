#!/usr/bin/env bash
# Включить adb по сети на телефоне, подключённом по USB.
# После этого APK можно ставить без кабеля — через ./android/deploy-adb.sh.
#
#   ./android/enable-wireless-adb.sh
#
# Работает на любом Android (в отличие от «Отладки по Wi-Fi» в Android 11+).
# Настройка сбрасывается после перезагрузки телефона — повторите при нужде.
set -euo pipefail

PORT="${PORT:-5555}"

command -v adb >/dev/null 2>&1 || { echo "Нужен adb (android-tools)." >&2; exit 1; }

mapfile -t serials < <(adb devices | awk 'NR>1 && $2=="device" {print $1}')
if [ "${#serials[@]}" -eq 0 ]; then
  cat >&2 <<'EOF'
Нет устройств по USB.

Подключите телефон кабелем и включите на нём «Отладка по USB»
(Настройки → Для разработчиков). Затем запустите скрипт снова.
EOF
  exit 1
fi
if [ "${#serials[@]}" -gt 1 ]; then
  echo "Подключено несколько устройств: ${serials[*]}" >&2
  echo "Оставьте нужное одно или задайте SERIAL=..." >&2
  exit 1
fi

serial="${serials[0]}"
echo "Телефон: ${serial}"

ip="$(adb -s "${serial}" shell ip -4 addr show wlan0 2>/dev/null \
  | awk '/inet / {sub(/\/.*/, "", $2); print $2; exit}' | tr -d '\r')"
if [ -z "${ip}" ]; then
  ip="$(adb -s "${serial}" shell ip route 2>/dev/null \
    | awk '/wlan/ {print $NF; exit}' | tr -d '\r')"
fi
[ -n "${ip}" ] || { echo "Не удалось узнать IP телефона в Wi-Fi." >&2; exit 1; }

echo "Включаю adb по сети на порту ${PORT}..."
adb -s "${serial}" tcpip "${PORT}" >/dev/null
sleep 2

echo
echo "Готово. Дальше без кабеля:"
echo "  ./android/deploy-adb.sh ${ip}"
echo
echo "Проверка подключения:"
echo "  adb connect ${ip}:${PORT}"
