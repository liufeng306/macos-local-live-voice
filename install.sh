#!/bin/bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
MODELS_DIR="$DIR/models"
PLIST_PATH="$HOME/Library/LaunchAgents/com.local-live-voice.agent.plist"

ASR_MODEL="sherpa-onnx-x-asr-480ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05"
PUNCT_MODEL="sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12-int8"

echo "==> 1/4 创建 Python 虚拟环境并安装依赖..."
if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 "$DIR/.venv"
  uv pip install --python "$DIR/.venv/bin/python" -r "$DIR/requirements.txt"
else
  python3 -m venv "$DIR/.venv"
  "$DIR/.venv/bin/pip" install --upgrade pip
  "$DIR/.venv/bin/pip" install -r "$DIR/requirements.txt"
fi

echo "==> 2/4 下载本地离线语音与标点模型 (~190MB)..."
mkdir -p "$MODELS_DIR"
if [ ! -d "$MODELS_DIR/$ASR_MODEL" ]; then
  curl -fL -o "$MODELS_DIR/asr.tar.bz2" \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/${ASR_MODEL}.tar.bz2"
  tar -xjf "$MODELS_DIR/asr.tar.bz2" -C "$MODELS_DIR"
  rm -f "$MODELS_DIR/asr.tar.bz2"
fi

if [ ! -d "$MODELS_DIR/$PUNCT_MODEL" ]; then
  curl -fL -o "$MODELS_DIR/punct.tar.bz2" \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/punctuation-models/${PUNCT_MODEL}.tar.bz2"
  tar -xjf "$MODELS_DIR/punct.tar.bz2" -C "$MODELS_DIR"
  rm -f "$MODELS_DIR/punct.tar.bz2"
fi

if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
fi

echo "==> 3/4 配置开机自启 LaunchAgent..."
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST_PATH" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.local-live-voice.agent</string>
    <key>ProgramArguments</key>
    <array>
        <string>$DIR/.venv/bin/python</string>
        <string>$DIR/live_voice.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$DIR</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$DIR/live_voice.log</string>
    <key>StandardErrorPath</key>
    <string>$DIR/live_voice.log</string>
</dict>
</plist>
EOF

echo "==> 4/4 启动服务并生成「应用程序」图标..."
launchctl bootout "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
chmod +x "$DIR/build_app.sh"
"$DIR/build_app.sh"

echo ""
echo "✅ 安装完成！顶部菜单栏出现 🎙️，应用程序中已生成「本地实时语音.app」。"
echo "   双击「本地实时语音.app」可随时打开图形设置面板调整快捷键、麦克风与停顿时长。"
echo "   默认快捷键：Control + Shift + R（按一下开始说话，再按一下结束）"
echo "   首次使用如提示权限，请在「系统设置 → 隐私与安全性」中开启 辅助功能 与 麦克风。"
