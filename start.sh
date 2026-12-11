#!/bin/bash
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
pkill -f "$DIR/live_voice.py" 2>/dev/null || true
sleep 0.3
nohup "$DIR/.venv/bin/python" "$DIR/live_voice.py" >> "$DIR/live_voice.log" 2>&1 &
echo "本地实时语音输入已启动 (PID: $!)"
