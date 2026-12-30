#!/usr/bin/env bash
# Собирает APK без Gradle и без интернета — только инструментами Android SDK.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(cd "$ROOT/.." && pwd)"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}"
OUT="$ROOT/build"
# Переопределения для вариантов сборки (другой package id, версия, имя файла).
APP="${MYMUSIC_APP_DIR:-$ROOT/app/src/main}"
VERSION_CODE="${VERSION_CODE:-112}"
VERSION_NAME="${VERSION_NAME:-1.12}"
OUT_APK="${OUT_APK:-$ROOT/MyMusic.apk}"

if [ ! -d "$SDK" ]; then
    echo "Android SDK не найден. Укажите ANDROID_HOME." >&2
    exit 1
fi

# Берём самый свежий android.jar (пути сортируются по версии).
PLATFORM_JAR="$(find "$SDK/platforms" -maxdepth 2 -name android.jar 2>/dev/null | sort -V | tail -1 || true)"
if [ -z "$PLATFORM_JAR" ]; then
    echo "Не найден platforms/android-*/android.jar в $SDK" >&2
    exit 1
fi

BUILD_TOOLS="$(ls -d "$SDK"/build-tools/* 2>/dev/null | sort -V | tail -1 || true)"
if [ -z "$BUILD_TOOLS" ]; then
    echo "Не найдены build-tools в $SDK" >&2
    exit 1
fi

AAPT2="$BUILD_TOOLS/aapt2"
D8="$BUILD_TOOLS/d8"
ZIPALIGN="$BUILD_TOOLS/zipalign"
APKSIGNER="$BUILD_TOOLS/apksigner"

for tool in "$AAPT2" "$D8" "$ZIPALIGN" "$APKSIGNER"; do
    if [ ! -x "$tool" ]; then
        echo "Не найден инструмент: $tool" >&2
        exit 1
    fi
done

command -v javac >/dev/null || { echo "Нужен javac (JDK 17+)." >&2; exit 1; }
command -v keytool >/dev/null || { echo "Нужен keytool из JDK." >&2; exit 1; }
command -v python3 >/dev/null || { echo "Нужен python3." >&2; exit 1; }

rm -rf "$OUT"
mkdir -p "$OUT/gen" "$OUT/classes" "$OUT/dex" "$OUT/assets"

echo "SDK:          $SDK"
echo "android.jar:  $PLATFORM_JAR"
echo "build-tools:  $BUILD_TOOLS"
echo

echo "[1/6] Ресурсы и веб-интерфейс для офлайн-режима"
"$AAPT2" compile --dir "$APP/res" -o "$OUT/res.zip"
cp -R "$PROJECT/web" "$OUT/assets/web"

echo "[2/6] Манифест и R.java"
"$AAPT2" link \
    -o "$OUT/base.apk" \
    -I "$PLATFORM_JAR" \
    --manifest "$APP/AndroidManifest.xml" \
    --java "$OUT/gen" \
    -A "$OUT/assets" \
    --min-sdk-version 24 \
    --target-sdk-version 33 \
    --version-code "$VERSION_CODE" \
    --version-name "$VERSION_NAME" \
    "$OUT/res.zip"

echo "[3/6] Java"
find "$APP/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
# --release 8 даёт Java 8 API из JDK (нужен LambdaMetafactory), а android.jar
# подключается как classpath — так же, как это делает Gradle.
javac -encoding UTF-8 --release 8 -Xlint:-options \
    -classpath "$PLATFORM_JAR" \
    -d "$OUT/classes" \
    @"$OUT/sources.txt"

echo "[4/6] DEX"
find "$OUT/classes" -name '*.class' > "$OUT/classes.txt"
"$D8" --lib "$PLATFORM_JAR" --min-api 24 --output "$OUT/dex" @"$OUT/classes.txt"

cp "$OUT/base.apk" "$OUT/unsigned.apk"
python3 - "$OUT/unsigned.apk" "$OUT/dex/classes.dex" <<'PY'
import sys
import zipfile

apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as archive:
    archive.write(dex, "classes.dex")
PY

echo "[5/6] Выравнивание"
"$ZIPALIGN" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"

echo "[6/6] Подпись"
KEYSTORE="$ROOT/mymusic.keystore"
if [ ! -f "$KEYSTORE" ]; then
    echo "Создаю локальный ключ подписи (он не нужен для публикации, только для установки)."
    keytool -genkeypair -noprompt \
        -keystore "$KEYSTORE" \
        -alias mymusic \
        -keyalg RSA -keysize 2048 -validity 10000 \
        -storepass mymusic -keypass mymusic \
        -dname "CN=MyMusic, O=Local, C=RU"
fi

"$APKSIGNER" sign \
    --ks "$KEYSTORE" \
    --ks-key-alias mymusic \
    --ks-pass pass:mymusic \
    --key-pass pass:mymusic \
    --min-sdk-version 24 \
    --v1-signing-enabled true \
    --v2-signing-enabled true \
    --v3-signing-enabled true \
    --out "$OUT_APK" \
    "$OUT/aligned.apk"

"$APKSIGNER" verify "$OUT_APK"
rm -rf "$OUT"

# Метаданные для обновления из приложения: сервер отдаёт их по
# /api/app/version, а сам APK — по /api/app/apk. В телефоне установка
# запускается штатным установщиком Android.
python3 - "$OUT_APK" "$VERSION_CODE" "$VERSION_NAME" "${UPDATE_NOTES:-}" <<'PY'
import hashlib
import json
import os
import sys
import time

apk, code, name, notes = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
apk = os.path.abspath(apk)
meta = {
    "versionCode": int(code),
    "versionName": name,
    "file": os.path.basename(apk),
    "size": os.path.getsize(apk),
    "sha256": hashlib.sha256(open(apk, "rb").read()).hexdigest(),
    "builtAt": int(time.time()),
    "notes": notes,
}
target = os.path.join(os.path.dirname(apk), "update.json")
with open(target, "w", encoding="utf-8") as handle:
    json.dump(meta, handle, ensure_ascii=False, indent=2)
    handle.write("\n")
print("Метаданные обновления:", target)
PY

echo
echo "Готово: $OUT_APK"
ls -lh "$OUT_APK"
