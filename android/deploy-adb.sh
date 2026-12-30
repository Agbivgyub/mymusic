#!/usr/bin/env bash
# Установить свежий APK на телефоны через adb: по USB или по сети (adb over TCP).
#
# Запускать на компьютере с исходниками:
#   ./android/deploy-adb.sh                 # все подключённые устройства + Android в Tailscale
#   ./android/deploy-adb.sh 100.78.237.39   # конкретный телефон (порт 5555 добавится сам)
#   ./android/deploy-adb.sh 192.168.1.135:5555
#   ./android/deploy-adb.sh --keep-data AAB00012877   # переустановить, сохранив данные
#
# По сети adb работает, только если на телефоне включена отладка по Wi-Fi
# (Android 11+) или один раз выполнен `adb tcpip 5555` по USB
# (см. ./android/enable-wireless-adb.sh). После перезагрузки телефона
# сетевую отладку нужно включать заново.
set -euo pipefail

KEEP_DATA=0
args=()
for arg in "$@"; do
  case "${arg}" in
    --keep-data|-k) KEEP_DATA=1 ;;
    *) args+=("${arg}") ;;
  esac
done
set -- ${args[@]+"${args[@]}"}

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
APK="${APK:-${SCRIPT_DIR}/MyMusic.apk}"
PKG="com.mymusic.player"
CONNECT_TIMEOUT="${CONNECT_TIMEOUT:-10}"

command -v adb >/dev/null 2>&1 || { echo "Нужен adb (android-tools)." >&2; exit 1; }
[ -f "${APK}" ] || { echo "Нет файла ${APK}. Соберите: ./android/build-apk.sh" >&2; exit 1; }

apk_version="$(grep -o '"versionName"[^,]*' "${SCRIPT_DIR}/update.json" 2>/dev/null | cut -d'"' -f4 || true)"
echo "APK: ${APK} ($(du -h "${APK}" | cut -f1)${apk_version:+, версия ${apk_version}})"

targets=()
if [ "$#" -gt 0 ]; then
  for arg in "$@"; do
    if adb devices | awk 'NR>1 {print $1}' | grep -qx "${arg}"; then
      # Уже подключённое устройство: USB-серийник или адрес с портом.
      targets+=("${arg}")
    elif [[ "${arg}" =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
      # IPv4 без порта — это адрес для отладки по сети.
      targets+=("${arg}:5555")
    else
      targets+=("${arg}")
    fi
  done
else
  # Уже подключённые по USB/сети устройства.
  while IFS= read -r serial; do
    [ -n "${serial}" ] && targets+=("${serial}")
  done < <(adb devices | awk 'NR>1 && $2=="device" {print $1}')

  # Android-устройства из Tailscale: пробуем adb connect, если порт открыт.
  if command -v tailscale >/dev/null 2>&1; then
    while IFS= read -r ip; do
      [ -n "${ip}" ] || continue
      case " ${targets[*]-} " in *" ${ip}:5555 "*) continue ;; esac
      if timeout 2 bash -c "</dev/tcp/${ip}/5555" 2>/dev/null; then
        targets+=("${ip}:5555")
      else
        echo "Пропускаю ${ip}: отладка по сети выключена (порт 5555 закрыт)."
      fi
    done < <(tailscale status 2>/dev/null | awk '$4=="android" && $0 !~ /offline/ {print $1}')
  fi
fi

if [ "${#targets[@]}" -eq 0 ]; then
  cat >&2 <<'EOF'
Не найдено ни одного устройства.

Варианты:
  1. Подключить телефон по USB (включена «Отладка по USB») и запустить снова.
  2. Включить отладку по Wi-Fi на телефоне и запустить:
       ./android/deploy-adb.sh <IP-телефона>
  3. Один раз по USB выполнить ./android/enable-wireless-adb.sh —
     после этого установка пойдёт по сети/Tailscale без кабеля.
EOF
  exit 1
fi

install_apk() {
  local target="$1"
  local out
  if out="$(adb -s "${target}" install -r -d "${APK}" 2>&1)"; then
    printf '%s\n' "${out}" | sed 's/^/  /'
    return 0
  fi
  printf '%s\n' "${out}" | sed 's/^/  /'
  LAST_INSTALL_OUT="${out}"
  return 1
}

show_version() {
  local target="$1"
  local version
  version="$(adb -s "${target}" shell dumpsys package "${PKG}" 2>/dev/null \
    | grep -m1 versionCode | tr -d ' \r' || true)"
  echo "  Установлено: ${version:-версия неизвестна}"
}

ok=0
fail=0
for target in "${targets[@]}"; do
  echo
  echo "== ${target}"
  if ! adb devices | awk 'NR>1 {print $1, $2}' | grep -qx "${target} device"; then
    if [[ "${target}" == *:* ]]; then
      echo "Подключаюсь по сети..."
      if ! timeout "${CONNECT_TIMEOUT}" adb connect "${target}" 2>&1 | grep -v '^$'; then
        echo "Не удалось подключиться к ${target}." >&2
        fail=$((fail + 1))
        continue
      fi
    fi
  fi

  LAST_INSTALL_OUT=""
  if install_apk "${target}"; then
    show_version "${target}"
    ok=$((ok + 1))
  elif [ "${KEEP_DATA}" -eq 1 ]; then
    echo "  Удаляю приложение с сохранением данных и ставлю заново..."
    if adb -s "${target}" shell cmd package uninstall -k "${PKG}" 2>&1 \
        | grep -q "Success" && install_apk "${target}"; then
      show_version "${target}"
      ok=$((ok + 1))
    else
      echo "  Ошибка установки на ${target}." >&2
      fail=$((fail + 1))
    fi
  else
    if printf '%s' "${LAST_INSTALL_OUT}" | grep -q "INSTALL_FAILED_UPDATE_INCOMPATIBLE"; then
      cat <<'EOF' >&2
  Подпись APK не совпадает с установленным приложением (сборка другим ключом).
  Обновление поверх невозможно. Поставить заново с сохранением данных:
    ./android/deploy-adb.sh --keep-data <устройство>
  Скрипт удалит пакет (`cmd package uninstall -k`) и установит APK заново.
EOF
    fi
    fail=$((fail + 1))
  fi
done

echo
echo "== Итог: установлено ${ok}, ошибок ${fail} =="
[ "${fail}" -eq 0 ]
