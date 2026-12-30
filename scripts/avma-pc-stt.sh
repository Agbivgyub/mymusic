#!/usr/bin/env bash
# Запускает sherpa-onnx online websocket server для AVMA (распознавание речи на ПК).
# Телефон подключается к этому серверу, когда ПК доступен по сети.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${SHERPA_BIN_DIR:-/tmp/opencode/sherpa-onnx-v2.0.4-linux-x64-shared-no-tts}"
MODEL_DIR="${AVMA_MODEL_DIR:-$ROOT/android-avma/app/src/main/assets/sherpa-ru}"
PORT="${AVMA_STT_PORT:-8767}"

if [ ! -x "$BIN_DIR/bin/sherpa-onnx-online-websocket-server" ]; then
  echo "Не найден sherpa-onnx-online-websocket-server в $BIN_DIR" >&2
  echo "Скачайте: https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-shared-no-tts.tar.bz2" >&2
  exit 1
fi
for f in encoder.int8.onnx decoder.onnx joiner.int8.onnx tokens.txt; do
  if [ ! -f "$MODEL_DIR/$f" ]; then
    echo "Нет модели: $MODEL_DIR/$f" >&2
    exit 1
  fi
done

export LD_LIBRARY_PATH="$BIN_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
echo "AVMA PC STT: ws://0.0.0.0:$PORT  (модель: $MODEL_DIR)"
exec "$BIN_DIR/bin/sherpa-onnx-online-websocket-server" \
  --port="$PORT" \
  --num-work-threads=2 \
  --tokens="$MODEL_DIR/tokens.txt" \
  --encoder="$MODEL_DIR/encoder.int8.onnx" \
  --decoder="$MODEL_DIR/decoder.onnx" \
  --joiner="$MODEL_DIR/joiner.int8.onnx" \
  --decoding-method=greedy_search \
  --max-active-paths=4 \
  --rule1-min-trailing-silence=2.0 \
  --rule2-min-trailing-silence=0.8 \
  --rule3-min-utterance-length=300
