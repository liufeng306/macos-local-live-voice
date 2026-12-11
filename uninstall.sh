#!/bin/bash
set -e
PLIST_PATH="$HOME/Library/LaunchAgents/com.local-live-voice.agent.plist"
launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
rm -f "$PLIST_PATH"
pkill -f "live_voice.py" 2>/dev/null || true
echo "✅ 已停止服务并移除开机自启项。"
