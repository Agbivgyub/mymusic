#!/usr/bin/env bash
# Собирает APK AVMA без Gradle — теми же инструментами Android SDK, что и MyMusic.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}"
APP="$ROOT/app/src/main"
OUT="$ROOT/build"
VERSION_CODE="${VERSION_CODE:-1}"
VERSION_NAME="${VERSION_NAME:-0.1}"
OUT_APK="${OUT_APK:-$ROOT/AVMA-$VERSION_NAME.apk}"

if [ ! -d "$SDK" ]; then
    echo "Android SDK не найден. Укажите ANDROID_HOME." >&2
    exit 1
fi

PLATFORM_JAR="$(find "$SDK/platforms" -maxdepth 2 -name android.jar 2>/dev/null | sort -V | tail -1 || true)"
BUILD_TOOLS="$(ls -d "$SDK"/build-tools/* 2>/dev/null | sort -V | tail -1 || true)"
if [ -z "$PLATFORM_JAR" ] || [ -z "$BUILD_TOOLS" ]; then
    echo "В $SDK нет platforms/android-*/android.jar или build-tools." >&2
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
mkdir -p "$OUT/gen" "$OUT/classes" "$OUT/dex"

echo "SDK:          $SDK"
echo "android.jar:  $PLATFORM_JAR"
echo "build-tools:  $BUILD_TOOLS"
echo

echo "[1/6] Ресурсы"
"$AAPT2" compile --dir "$APP/res" -o "$OUT/res.zip"

echo "[2/6] Манифест и R.java"
"$AAPT2" link \
    -o "$OUT/base.apk" \
    -I "$PLATFORM_JAR" \
    --manifest "$APP/AndroidManifest.xml" \
    --java "$OUT/gen" \
    --min-sdk-version 24 \
    --target-sdk-version 33 \
    --version-code "$VERSION_CODE" \
    --version-name "$VERSION_NAME" \
    "$OUT/res.zip"

echo "[3/6] Java"
# Внешние зависимости: app/libs/*.jar и classes.jar из *.aar
mkdir -p "$OUT/libs" "$OUT/aar"
CLASSPATH="$PLATFORM_JAR"
if compgen -G "$ROOT/app/libs/*.jar" > /dev/null; then
    for jar in "$ROOT"/app/libs/*.jar; do
        CLASSPATH="$CLASSPATH:$jar"
    done
fi
if compgen -G "$ROOT/app/libs/*.aar" > /dev/null; then
    for aar in "$ROOT"/app/libs/*.aar; do
        name="$(basename "$aar" .aar)"
        rm -rf "$OUT/aar/$name"
        mkdir -p "$OUT/aar/$name"
        unzip -oq "$aar" -d "$OUT/aar/$name"
        if [ -f "$OUT/aar/$name/classes.jar" ]; then
            CLASSPATH="$CLASSPATH:$OUT/aar/$name/classes.jar"
        fi
    done
fi
find "$APP/java" "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
javac -encoding UTF-8 --release 8 -Xlint:-options \
    -classpath "$CLASSPATH" \
    -d "$OUT/classes" \
    @"$OUT/sources.txt"

echo "[4/6] DEX"
# Собираем classpath для d8: наши классы + jar из AAR.
D8_ARGS=()
# AAR classes.jar тоже должны стать DEX.
if compgen -G "$OUT/aar/*/classes.jar" > /dev/null; then
    for jar in "$OUT"/aar/*/classes.jar; do
        D8_ARGS+=("$jar")
    done
fi
if compgen -G "$ROOT/app/libs/*.jar" > /dev/null; then
    for jar in "$ROOT"/app/libs/*.jar; do
        D8_ARGS+=("$jar")
    done
fi
find "$OUT/classes" -name '*.class' > "$OUT/classes.txt"
"$D8" --lib "$PLATFORM_JAR" --min-api 24 --output "$OUT/dex" "${D8_ARGS[@]}" @"$OUT/classes.txt"

cp "$OUT/base.apk" "$OUT/unsigned.apk"
python3 - "$OUT/unsigned.apk" "$OUT/dex" "$ROOT/app/src/main/assets" "$OUT/aar" <<'PY'
import os, sys, zipfile

apk, dex_dir, assets_dir, aar_dir = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as archive:
    # DEX (включая classes2.dex от зависимостей)
    for name in sorted(os.listdir(dex_dir)):
        if name.endswith('.dex'):
            archive.write(os.path.join(dex_dir, name), name)
    # Assets
    if os.path.isdir(assets_dir):
        for root, _, files in os.walk(assets_dir):
            for f in files:
                full = os.path.join(root, f)
                rel = os.path.relpath(full, assets_dir).replace(os.sep, '/')
                archive.write(full, 'assets/' + rel)
    # JNI libs из AAR (только arm64-v8a, чтобы APK не раздувался)
    if os.path.isdir(aar_dir):
        for aar_name in os.listdir(aar_dir):
            jni = os.path.join(aar_dir, aar_name, 'jni')
            if not os.path.isdir(jni):
                continue
            for root, _, files in os.walk(jni):
                for f in files:
                    full = os.path.join(root, f)
                    rel = os.path.relpath(full, jni).replace(os.sep, '/')
                    if rel.startswith('arm64-v8a/'):
                        archive.write(full, 'lib/' + rel)
PY

echo "[5/6] Выравнивание"
"$ZIPALIGN" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"

echo "[6/6] Подпись"
KEYSTORE="$ROOT/avma.keystore"
if [ ! -f "$KEYSTORE" ]; then
    keytool -genkeypair -noprompt \
        -keystore "$KEYSTORE" \
        -alias avma \
        -keyalg RSA -keysize 2048 -validity 10000 \
        -storepass avma2026 -keypass avma2026 \
        -dname "CN=AVMA, O=Local, C=RU"
fi

"$APKSIGNER" sign \
    --ks "$KEYSTORE" \
    --ks-key-alias avma \
    --ks-pass pass:avma2026 \
    --key-pass pass:avma2026 \
    --min-sdk-version 24 \
    --v1-signing-enabled true \
    --v2-signing-enabled true \
    --v3-signing-enabled true \
    --out "$OUT_APK" \
    "$OUT/aligned.apk"

"$APKSIGNER" verify "$OUT_APK"
rm -rf "$OUT"

echo
echo "Готово: $OUT_APK"
ls -lh "$OUT_APK"
