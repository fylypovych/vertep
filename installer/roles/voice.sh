#!/usr/bin/env bash
# Audio module hook: configure TTS runtime directories.
set -euo pipefail
ROOT=$1
MODULE=$2
if [[ "$MODULE" != "audio" ]]; then
  exit 0
fi
echo "Configuring Audio module..."
install -d -m 0750 "$ROOT/storage/voices"
install -d -m 0750 "$ROOT/models/tts"
if command -v espeak-ng >/dev/null 2>&1; then
  echo "espeak-ng found: $(espeak-ng --version 2>/dev/null || echo 'unknown')"
else
  echo "espeak-ng not installed; Audio module will use remote TTS service."
fi
