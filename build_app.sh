#!/bin/bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
APP_PATH="/Applications/本地实时语音.app"
ICONSET="/tmp/LocalLiveVoice.iconset"

echo "==> 生成极简红点音波 App 图标..."
rm -rf "$ICONSET"
mkdir -p "$ICONSET"

"$DIR/.venv/bin/python" - << 'PYEOF'
import os, Cocoa, Quartz

iconset = "/tmp/LocalLiveVoice.iconset"
sizes = [16, 32, 64, 128, 256, 512]

def render_png(px: int, out_path: str):
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(None, px, px, 8, px * 4, cs, Quartz.kCGImageAlphaPremultipliedLast)
    s = float(px)

    # Rounded dark squircle background
    margin = s * 0.08
    rect = Quartz.CGRectMake(margin, margin, s - 2 * margin, s - 2 * margin)
    r = s * 0.22
    path = Quartz.CGPathCreateWithRoundedRect(rect, r, r, None)
    Quartz.CGContextAddPath(ctx, path)
    Quartz.CGContextSetRGBFillColor(ctx, 0.09, 0.10, 0.14, 1.0)
    Quartz.CGContextFillPath(ctx)

    # Subtle border
    Quartz.CGContextAddPath(ctx, path)
    Quartz.CGContextSetRGBStrokeColor(ctx, 1.0, 1.0, 1.0, 0.14)
    Quartz.CGContextSetLineWidth(ctx, max(1.0, s * 0.015))
    Quartz.CGContextStrokePath(ctx)

    # Apple-red recording dot on the left
    dot_d = s * 0.15
    dot_x = s * 0.20
    dot_y = (s - dot_d) / 2.0
    Quartz.CGContextSetRGBFillColor(ctx, 1.0, 0.23, 0.19, 1.0)
    Quartz.CGContextFillEllipseInRect(ctx, Quartz.CGRectMake(dot_x, dot_y, dot_d, dot_d))

    # 5 crisp white waveform bars on the right
    heights = [0.18, 0.36, 0.48, 0.32, 0.18]
    bar_w = s * 0.055
    gap = s * 0.092
    x0 = s * 0.42
    Quartz.CGContextSetRGBFillColor(ctx, 0.96, 0.97, 1.0, 0.95)
    for i, hf in enumerate(heights):
        bh = s * hf
        bx = x0 + i * gap
        by = (s - bh) / 2.0
        br = bar_w / 2.0
        bp = Quartz.CGPathCreateWithRoundedRect(Quartz.CGRectMake(bx, by, bar_w, bh), br, br, None)
        Quartz.CGContextAddPath(ctx, bp)
        Quartz.CGContextFillPath(ctx)

    img = Quartz.CGBitmapContextCreateImage(ctx)
    url = Cocoa.NSURL.fileURLWithPath_(out_path)
    dest = Quartz.CGImageDestinationCreateWithURL(url, "public.png", 1, None)
    Quartz.CGImageDestinationAddImage(dest, img, None)
    Quartz.CGImageDestinationFinalize(dest)

for sz in sizes:
    render_png(sz, os.path.join(iconset, f"icon_{sz}x{sz}.png"))
    render_png(sz * 2, os.path.join(iconset, f"icon_{sz}x{sz}@2x.png"))
PYEOF

echo "==> 创建 $APP_PATH ..."
rm -rf "$APP_PATH"
mkdir -p "$APP_PATH/Contents/MacOS" "$APP_PATH/Contents/Resources"
iconutil -c icns "$ICONSET" -o "$APP_PATH/Contents/Resources/AppIcon.icns"
rm -rf "$ICONSET"

cat > "$APP_PATH/Contents/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>本地实时语音</string>
    <key>CFBundleDisplayName</key>
    <string>本地实时语音</string>
    <key>CFBundleIdentifier</key>
    <string>com.local-live-voice.launcher</string>
    <key>CFBundleVersion</key>
    <string>1.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleExecutable</key>
    <string>LocalLiveVoice</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>LSUIElement</key>
    <true/>
</dict>
</plist>
EOF

cat > "$APP_PATH/Contents/MacOS/LocalLiveVoice" << EOF
#!/bin/bash
PROJECT_DIR="$DIR"
PID=\$(pgrep -f "\$PROJECT_DIR/live_voice.py" | head -n 1)
if [ -n "\$PID" ]; then
  kill -USR1 "\$PID"
else
  nohup "\$PROJECT_DIR/.venv/bin/python" "\$PROJECT_DIR/live_voice.py" >> "\$PROJECT_DIR/live_voice.log" 2>&1 &
  NEW_PID=\$!
  sleep 1.8
  kill -USR1 "\$NEW_PID" 2>/dev/null || true
fi
EOF
chmod +x "$APP_PATH/Contents/MacOS/LocalLiveVoice"

echo "✅ 已生成应用：$APP_PATH"
