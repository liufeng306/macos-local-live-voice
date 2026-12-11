# macos-local-live-voice

一款 **100% 本地离线、零云端上传、零广告** 的 **macOS 专用** 实时流式语音输入工具。  
光标停在任意输入框，按快捷键即可**边说边实时出字**，说话停顿自动补齐中文标点符号（`，` `。` `？`），附带独立 App 图标、原生图形设置面板以及极简「小红点 + 实时音波」录音指示胶囊。

> **系统要求**：本工具基于 macOS 原生框架（Cocoa / Quartz / LaunchAgent）开发，**仅支持 macOS**（推荐 Apple Silicon M1/M2/M3/M4，macOS 13 及以上；暂不支持 Windows / Linux）。

---

## 核心特性

* **纯本地离线**：基于 `sherpa-onnx` 2026 中英双语流式模型 + `ct-transformer` 本地中文标点模型，断网可用，声音与文本绝不出本机。
* **在哪儿输入就在哪儿显示**：文字直接实时上屏到当前光标所在输入框（适配 VS Code、Cursor、Antigravity、Codex、浏览器、微信、备忘录等），并内置**访达/桌面防误粘贴保护**，绝不会误建桌面剪贴文件。
* **停顿自动加标点**：自然停顿（默认 `1.05 秒`，可在面板自由拖动调节）自动补齐逗号/句号/问号，自动清理中文标点前后多余空格。
* **通用音频设备即插即选**：支持 **Mac 自带麦克风、蓝牙耳机 / AirPods、有线/USB 外接话筒、蓝牙语音遥控器（如 Google TV T1 + Remote Buddy）以及各类通过蓝牙或 Wi-Fi 接入 macOS 的虚拟音频输入设备**。只要系统识别到设备，打开设置面板即可在下拉菜单中实时看到并一键切换。
* **独立 App 图标 + 原生图形设置面板**：一键安装后自动在「应用程序」中生成 **`本地实时语音.app`**，双击即可打开设置窗口，可视化调整快捷键、麦克风、停顿时长与提示样式，**无需改代码、保存即热生效**。
* **极简视觉提醒**：顶部菜单栏常驻 `🎙️` / `🔴`，录音时在屏幕底部弹出极简迷你胶囊（6px 红点 + 5 根随音量实时跳动的细白音波），不抢焦点、鼠标穿透。
* **轻量省内存**：全套代码 + 环境 + 离线模型仅约 `340 MB` 磁盘空间，常驻内存约 `250～350 MB`，16GB Mac 毫无压力。

---

## 快速安装（macOS）

```bash
git clone https://github.com/liufeng306/macos-local-live-voice.git
cd macos-local-live-voice
chmod +x install.sh uninstall.sh start.sh build_app.sh
./install.sh
```

安装脚本会自动完成：
1. 创建独立 Python 虚拟环境并安装依赖（优先使用 `uv`）；
2. 下载官方 `int8` 量化版流式双语模型（约 127 MB）与中文标点模型（约 62 MB）；
3. 配置 macOS LaunchAgent 开机自启并立即启动；
4. 自动在 `/Applications/` 中生成带专属图标的 **`本地实时语音.app`**。

> **首次权限说明**：首次运行需在「系统设置 → 隐私与安全性」中授予 **辅助功能**（用于监听全局快捷键与实时上屏）和 **麦克风** 权限。

---

## 使用方法

1. **打开设置面板（切换麦克风 / 调参数）**：
   * 在「应用程序」中双击 **`本地实时语音.app`**（或点击顶部菜单栏 `🎙️` → **「打开设置面板…」**）；
   * 在 **「优先麦克风」** 下拉框中直接选择你的蓝牙耳机、USB 话筒、Wi-Fi/蓝牙虚拟麦克风、遥控器麦克风或 Mac 自带麦，点 **「保存并生效」** 即可即时切换。
2. **开始 / 结束录音**：
   * 默认按一下 **`Control + Shift + R`** 开始说话，再按一下结束（可在面板中自由修改为任意组合键）；
   * **搭配蓝牙语音遥控器（可选）**：如使用 Remote Buddy + 谷歌 T1 遥控器，将 Remote Buddy 语音键设为点按触发 `Control + Shift + R`，即可直接用遥控器一键说话。

---

## 配置文件说明（`config.json`）

除图形面板外，也支持直接编辑项目目录下的 `config.json`（参考 `config.example.json`）：

```json
{
  "hotkey": "ctrl+shift+r",
  "preferred_mic": "",
  "endpoint_silence_sec": 1.05,
  "show_indicator": true,
  "live_direct_mode": true,
  "num_threads": 6
}
```

| 配置项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `hotkey` | 全局开关快捷键（支持 `ctrl`/`shift`/`opt`/`cmd` + 字母/功能键） | `"ctrl+shift+r"` |
| `preferred_mic` | 优先使用的麦克风名称（留空则自动跟随系统或已连的 Remote Buddy Mic） | `""` |
| `endpoint_silence_sec` | 停顿多少秒判定为一句话结束并加标点（面板支持 `0.6～2.0s` 拖动） | `1.05` |
| `show_indicator` | 是否在屏幕底部显示「小红点 + 实时音波」迷你指示胶囊 | `true` |
| `live_direct_mode` | `true` 为边说边直接进框，`false` 为停顿后分段上屏 | `true` |
| `num_threads` | 本地推理线程数 | `6` |

---

## 卸载

```bash
./uninstall.sh
rm -rf /Applications/本地实时语音.app
```

随后直接删除项目文件夹即可，零残留。

## 致谢与协议

* 语音与标点推理引擎：[k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)
* 开源协议：[MIT License](./LICENSE)
