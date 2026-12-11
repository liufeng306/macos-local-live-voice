# macos-local-live-voice

一款 **100% 本地离线、零云端上传、零广告** 的 macOS 实时流式语音输入工具。  
光标停在任意输入框，按快捷键即可**边说边实时出字**，说话停顿自动补齐中文标点符号（`，` `。` `？`），并附带极简苹果风「小红点 + 实时音波」录音指示胶囊。

---

## 核心特性

* **纯本地离线**：基于 `sherpa-onnx` 2026 中英双语流式模型 + `ct-transformer` 本地中文标点模型，断网可用，声音和文本不出本机。
* **在哪儿输入就在哪儿显示**：不弹遮挡屏幕的大字幕框，文字直接实时上屏到当前光标所在输入框（适配 Antigravity、VS Code、Codex、浏览器、微信、备忘录等）。
* **停顿自动加标点**：自然停顿（默认 `1.05 秒`）自动补齐逗号/句号/问号，自动清理中文标点前后的多余空格。
* **极简视觉提醒**：顶部菜单栏常驻 `🎙️` / `🔴`，录音时在屏幕底部弹出极简迷你胶囊（6px 红点 + 5 根随音量实时跳动的细白音波），不抢焦点、鼠标穿透。
* **轻量省内存**：常驻内存约 `250～350 MB`，不依赖大语言模型，16GB Mac 毫无压力。
* **硬件友好**：开箱支持普通麦克风，也可无缝配合蓝牙语音遥控器（如 Google TV T1 遥控器 + Remote Buddy）。

---

## 快速安装（macOS Apple Silicon）

```bash
git clone https://github.com/liufeng306/macos-local-live-voice.git
cd macos-local-live-voice
chmod +x install.sh uninstall.sh start.sh
./install.sh
```

安装脚本会自动完成：
1. 创建独立 Python 虚拟环境并安装依赖（优先使用 `uv`）；
2. 下载官方 `int8` 量化版流式双语模型（约 127 MB）与中文标点模型（约 62 MB）；
3. 配置 macOS LaunchAgent 开机自启并立即启动。

> **权限说明**：首次运行需在「系统设置 → 隐私与安全性」中授予 **辅助功能**（用于监听全局快捷键与自动上屏）和 **麦克风** 权限。

---

## 使用方法

* **开始 / 结束录音**：按一下 **`Control + Shift + R`** 开始说话，再按一下结束；
* **顶部菜单栏 `🎙️`**：可一键切换「边说边直接进框」或「停顿分段进框」，以及退出程序；
* **搭配蓝牙遥控器（可选）**：如果你使用 Remote Buddy + 谷歌 T1 蓝牙遥控器，将 Remote Buddy 的语音键设为点按触发 `Control + Shift + R` 即可自动优先接入 `Remote Buddy Mic`。

---

## 自定义配置（`config.json`）

复制 `config.example.json` 为 `config.json` 并按需修改，然后运行 `./start.sh`（或重启 LaunchAgent）：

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
| `preferred_mic` | 优先使用的麦克风名称关键词（留空则优先 `Remote Buddy`，否则系统默认） | `""` |
| `endpoint_silence_sec` | 停顿多少秒判定为一句话结束并加标点 | `1.05` |
| `show_indicator` | 是否在屏幕底部显示「小红点 + 实时音波」迷你指示胶囊 | `true` |
| `live_direct_mode` | `true` 为边说边直接进框，`false` 为停顿后分段上屏 | `true` |
| `num_threads` | 本地推理线程数 | `6` |

---

## 卸载

```bash
./uninstall.sh
```

随后直接删除项目文件夹即可，零残留。

## 致谢与协议

* 语音与标点推理引擎：[k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)
* 开源协议：[MIT License](./LICENSE)
