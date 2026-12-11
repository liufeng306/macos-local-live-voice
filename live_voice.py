#!/usr/bin/env python3
"""
本地实时离线语音输入工具 (macOS Apple Silicon)
- 流式实时出字（浮窗毫秒级可见，不抢当前输入框焦点）
- 停顿自动加中文标点并实时分段上屏（不抖光标、不吞字）
- 对接 Remote Buddy / T1 遥控器语音键（Control + Shift + R 点按开关）
- 100% 本地离线运行，零联网、零上传
"""

import ast
import glob
import html
import json
import operator
import os
import queue
import re
import signal
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import sherpa_onnx
import sounddevice as sd

import Cocoa
import objc
import Quartz
from Foundation import NSObject, NSTimer

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
CONFIG_PATH = BASE_DIR / "config.json"

TARGET_SAMPLE_RATE = 16000
DEBOUNCE_SEC = 0.35

DEFAULT_CONFIG = {
    "hotkey": "ctrl+shift+r",
    "assistant_hotkey": "ctrl+shift+space",
    "preferred_mic": "",
    "endpoint_silence_sec": 1.05,
    "show_indicator": True,
    "live_direct_mode": True,
    "auto_polish": True,
    "custom_replacements": {},
    "num_threads": 6,
}

DEFAULT_REPLACEMENTS = {
    "欧拉玛": "Ollama",
    "GitUp": "GitHub",
    "gitup": "GitHub",
    "A P P": "App",
    "A I": "AI",
    "睡一下": "试一下",
    "打到我想要": "达到我想要",
    "豆猫输入法": "豆包输入法",
}


def polish_spoken_text(text: str, custom_rules: dict | None = None) -> str:
    """Zero-RAM local text polisher: removes Chinese fillers, stutters, and common ASR homophones."""
    if not text:
        return ""
    s = text.strip()
    # 1. Normalize spaced English acronyms like "A P P" -> "App", "A P I" -> "API"
    s = re.sub(r"\bA\s+P\s+P\b", "App", s, flags=re.IGNORECASE)
    s = re.sub(r"\bA\s+P\s+I\b", "API", s, flags=re.IGNORECASE)
    s = re.sub(r"\bA\s+I\b", "AI", s, flags=re.IGNORECASE)

    # 2. Apply built-in and user custom replacements
    rules = dict(DEFAULT_REPLACEMENTS)
    if isinstance(custom_rules, dict):
        rules.update(custom_rules)
    for src, dst in rules.items():
        if src:
            s = s.replace(src, dst)

    # 3. Strip leading/standalone spoken fillers
    s = re.sub(r"^(?:[呃嗯啊哦哎]\s*[，,。.]?\s*)+", "", s)
    s = re.sub(r"([，。？！])\s*(?:[呃嗯啊]\s*[，,]?\s*)+", r"\1", s)
    s = re.sub(r"(?:就是说|然后呢|怎么说呢)[，,]?", "", s)

    # 4. Collapse accidental adjacent stutter repeats (2~4 CJK chars repeated twice)
    s = re.sub(r"([\u4e00-\u9fff]{2,4})\1", r"\1", s)
    s = re.sub(r"(这个|那个|就是|然后|可以|应该|需要|问题)\s*[，,]?\s*\1", r"\1", s)

    # 5. Clean duplicate / stray punctuation
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"[。.]{2,}", "。", s)
    s = re.sub(r"，。", "。", s)
    s = re.sub(r"^[,，。、]+", "", s)
    return normalize_chinese_punct(s)


def safe_eval_math(expr: str) -> str | None:
    """Safely evaluate basic arithmetic expressions locally."""
    cleaned = expr.strip().replace("×", "*").replace("÷", "/").replace("（", "(").replace("）", ")")
    if not re.fullmatch(r"[0-9\.\+\-\*/\(\)\s%]+", cleaned):
        return None
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Mod: operator.mod,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def _eval(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.operand))
        raise ValueError("unsupported")

    try:
        val = _eval(ast.parse(cleaned, mode="eval").body)
        if isinstance(val, float) and val.is_integer():
            val = int(val)
        elif isinstance(val, float):
            val = round(val, 6)
        return f"{cleaned} = {val}"
    except Exception:
        return None


def free_web_search(query: str, max_results: int = 5) -> list[dict]:
    """Free keyless web search using Bing/DuckDuckGo HTML endpoints (Python stdlib only)."""
    q = query.strip()
    if not q:
        return []
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    ctx = ssl.create_default_context()

    def _clean(raw: str) -> str:
        txt = re.sub(r"<[^>]+>", "", raw)
        return re.sub(r"\s+", " ", html.unescape(txt)).strip()

    # 1. Try Bing HTML (fast & reliable in China and globally)
    try:
        url = f"https://cn.bing.com/search?q={urllib.parse.quote(q)}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
            page = resp.read().decode("utf-8", errors="ignore")
        blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', page, flags=re.S)
        results = []
        for b in blocks:
            m_title = re.search(r"<h2[^>]*>.*?<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>", b, flags=re.S)
            if not m_title:
                continue
            link = html.unescape(m_title.group(1))
            title = _clean(m_title.group(2))
            m_snip = re.search(r"<p[^>]*>(.*?)</p>", b, flags=re.S)
            snippet = _clean(m_snip.group(1)) if m_snip else ""
            if title:
                results.append({"title": title, "snippet": snippet, "url": link})
            if len(results) >= max_results:
                break
        if results:
            return results
    except Exception as e:
        log(f"Bing 搜索回退: {e}")

    # 2. Fallback: DuckDuckGo HTML
    try:
        url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(q)}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
            page = resp.read().decode("utf-8", errors="ignore")
        titles = re.findall(r'class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, flags=re.S)
        snips = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', page, flags=re.S)
        results = []
        for idx, (link, raw_t) in enumerate(titles[:max_results]):
            title = _clean(raw_t)
            snippet = _clean(snips[idx]) if idx < len(snips) else ""
            results.append({"title": title, "snippet": snippet, "url": html.unescape(link)})
        return results
    except Exception as e:
        log(f"DuckDuckGo 搜索失败: {e}")
        return []

MAC_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31,
    "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    "space": 49, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79, "f19": 80,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as e:
            log(f"读取 config.json 失败，使用默认配置: {e}")
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"保存 config.json 失败: {e}")


def list_input_devices() -> list[str]:
    names = []
    try:
        for dev in sd.query_devices():
            if dev.get("max_input_channels", 0) > 0:
                name = dev.get("name", "").strip()
                if name and name not in names:
                    names.append(name)
    except Exception:
        pass
    return names


def parse_hotkey(spec: str) -> tuple[int, bool, bool, bool, bool]:
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    need_ctrl = any(p in ("ctrl", "control") for p in parts)
    need_shift = "shift" in parts
    need_opt = any(p in ("opt", "option", "alt") for p in parts)
    need_cmd = any(p in ("cmd", "command", "meta") for p in parts)
    key_parts = [p for p in parts if p not in ("ctrl", "control", "shift", "opt", "option", "alt", "cmd", "command", "meta")]
    key_name = key_parts[-1] if key_parts else "r"
    keycode = MAC_KEYCODES.get(key_name, 15)
    return keycode, need_ctrl, need_shift, need_opt, need_cmd


def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def find_asr_files() -> dict:
    asr_dirs = sorted(MODELS_DIR.glob("sherpa-onnx-*streaming*"))
    if not asr_dirs:
        raise FileNotFoundError(f"未找到流式语音模型目录: {MODELS_DIR}")
    d = asr_dirs[0]

    def pick(pattern: str) -> str:
        cands = sorted(d.glob(pattern))
        # Prefer int8
        int8 = [c for c in cands if "int8" in c.name]
        chosen = int8[0] if int8 else (cands[0] if cands else None)
        if not chosen:
            raise FileNotFoundError(f"模型目录缺少 {pattern}: {d}")
        return str(chosen)

    return {
        "dir": str(d),
        "encoder": pick("encoder*.onnx"),
        "decoder": pick("decoder*.onnx"),
        "joiner": pick("joiner*.onnx"),
        "tokens": pick("tokens.txt"),
    }


def find_punct_files() -> dict | None:
    p_dirs = sorted(MODELS_DIR.glob("sherpa-onnx-punct-*"))
    if not p_dirs:
        return None
    d = p_dirs[0]
    models = sorted(d.glob("model*.onnx"))
    int8 = [m for m in models if "int8" in m.name]
    chosen = int8[0] if int8 else (models[0] if models else None)
    if not chosen:
        return None
    return {"dir": str(d), "model": str(chosen)}


def normalize_chinese_punct(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    # Normalize ASCII punctuation adjacent to CJK characters to full-width
    text = re.sub(r"(?<=[\u4e00-\u9fff]),\s*", "，", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\.\s*", "。", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\?\s*", "？", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])!\s*", "！", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff]);\s*", "；", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff]):\s*", "：", text)
    # Remove spaces between CJK characters and after CJK punctuation
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"(?<=[，。？！、；：])\s+", "", text)
    text = re.sub(r"\s+(?=[，。？！、；：])", "", text)
    return text


def has_punctuation(text: str) -> bool:
    return bool(re.search(r"[，。？！、；：,.?!;:]", text))


def pick_input_device(preferred_mic: str = "") -> tuple[int | None, str, int]:
    """Pick preferred mic (or Remote Buddy Mic if connected), otherwise system default."""
    try:
        devices = sd.query_devices()
        targets = [preferred_mic] if preferred_mic else ["Remote Buddy"]
        for target in targets:
            if not target:
                continue
            for idx, dev in enumerate(devices):
                name = dev.get("name", "")
                if dev.get("max_input_channels", 0) > 0 and target.lower() in name.lower():
                    sr = int(dev.get("default_samplerate") or 48000)
                    return idx, name, sr
        default_idx = sd.default.device[0]
        if default_idx is not None and default_idx >= 0:
            dev = devices[default_idx]
            sr = int(dev.get("default_samplerate") or 48000)
            return default_idx, dev.get("name", "Default"), sr
    except Exception as e:
        log(f"查询麦克风失败，使用系统默认: {e}")
    return None, "System Default", 48000


def resample_to_16k(samples: np.ndarray, src_rate: int) -> np.ndarray:
    if src_rate == TARGET_SAMPLE_RATE or len(samples) == 0:
        return samples.astype(np.float32, copy=False)
    dst_len = max(1, int(round(len(samples) * TARGET_SAMPLE_RATE / src_rate)))
    x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def is_safe_to_inject() -> bool:
    """Block Cmd+V / Backspace when Finder/Desktop is focused outside a text input field."""
    try:
        front = Cocoa.NSWorkspace.sharedWorkspace().frontmostApplication()
        if front and front.bundleIdentifier() == "com.apple.finder":
            # Only allow injection in Finder if actually focused on a text field (rename / search)
            import ctypes
            from ApplicationServices import (
                AXUIElementCreateSystemWide,
                AXUIElementCopyAttributeValue,
            )
            sys_elem = AXUIElementCreateSystemWide()
            err, focused = AXUIElementCopyAttributeValue(sys_elem, "AXFocusedUIElement", None)
            if err != 0 or focused is None:
                return False
            err2, role = AXUIElementCopyAttributeValue(focused, "AXRole", None)
            if err2 != 0 or role not in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"):
                return False
    except Exception:
        # Fallback: if Finder is frontmost and AX check fails, stay safe and skip
        try:
            front = Cocoa.NSWorkspace.sharedWorkspace().frontmostApplication()
            if front and front.bundleIdentifier() == "com.apple.finder":
                return False
        except Exception:
            pass
    return True


def send_backspaces(count: int) -> None:
    if count <= 0 or not is_safe_to_inject():
        return
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    for _ in range(count):
        down = Quartz.CGEventCreateKeyboardEvent(src, 51, True)   # Delete/Backspace
        up = Quartz.CGEventCreateKeyboardEvent(src, 51, False)
        Quartz.CGEventPost(Quartz.kCGAnnotatedSessionEventTap, down)
        Quartz.CGEventPost(Quartz.kCGAnnotatedSessionEventTap, up)
        time.sleep(0.006)


def paste_text_raw(text: str) -> None:
    """Paste text into frontmost app via NSPasteboard + Cmd+V (caller manages clipboard restore)."""
    if not text or not is_safe_to_inject():
        return
    pb = Cocoa.NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.setString_forType_(text, Cocoa.NSPasteboardTypeString)

    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    down = Quartz.CGEventCreateKeyboardEvent(src, 9, True)
    Quartz.CGEventSetFlags(down, Quartz.kCGEventFlagMaskCommand)
    up = Quartz.CGEventCreateKeyboardEvent(src, 9, False)
    Quartz.CGEventSetFlags(up, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventPost(Quartz.kCGAnnotatedSessionEventTap, down)
    Quartz.CGEventPost(Quartz.kCGAnnotatedSessionEventTap, up)
    time.sleep(0.015)


def apply_live_diff(prev_text: str, new_text: str) -> None:
    """Minimal diff edit directly inside the active input box."""
    if prev_text == new_text:
        return
    lcp = 0
    max_len = min(len(prev_text), len(new_text))
    while lcp < max_len and prev_text[lcp] == new_text[lcp]:
        lcp += 1
    del_count = len(prev_text) - lcp
    add_text = new_text[lcp:]
    if del_count > 0:
        send_backspaces(del_count)
    if add_text:
        paste_text_raw(add_text)


class SpeechEngine:
    def __init__(self, cfg: dict) -> None:
        asr_files = find_asr_files()
        log(f"加载本地流式语音模型: {asr_files['dir']}")
        self.recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=asr_files["tokens"],
            encoder=asr_files["encoder"],
            decoder=asr_files["decoder"],
            joiner=asr_files["joiner"],
            num_threads=int(cfg.get("num_threads", 6)),
            sample_rate=TARGET_SAMPLE_RATE,
            feature_dim=80,
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=2.2,
            rule2_min_trailing_silence=float(cfg.get("endpoint_silence_sec", 1.05)),
            rule3_min_utterance_length=25.0,
            decoding_method="greedy_search",
            provider="cpu",
        )
        self.cfg = cfg
        self.punct = None
        punct_files = find_punct_files()
        if punct_files:
            log(f"加载本地中文标点模型: {punct_files['dir']}")
            cfg = sherpa_onnx.OfflinePunctuationConfig(
                model=sherpa_onnx.OfflinePunctuationModelConfig(
                    ct_transformer=punct_files["model"],
                    num_threads=2,
                    debug=False,
                    provider="cpu",
                )
            )
            self.punct = sherpa_onnx.OfflinePunctuation(cfg)
        log("本地模型全部加载完成")

    def add_punctuation(self, text: str, is_final: bool = False) -> str:
        text = normalize_chinese_punct(text)
        if not text:
            return ""
        # Run ct-transformer when streaming ASR produced no punctuation
        if self.punct is not None and not has_punctuation(text):
            raw_no_punct = re.sub(r"[，。？！、；：,.?!;:]", "", text)
            if len(raw_no_punct) >= 3:
                try:
                    puncted = self.punct.add_punctuation(raw_no_punct)
                    puncted = normalize_chinese_punct(puncted)
                    if puncted:
                        text = puncted
                except Exception as e:
                    log(f"标点模型处理异常: {e}")
        # Ensure natural pause punctuation when segment finishes
        if is_final and text and text[-1] not in "，。？！、；：,.?!;:":
            text += "。" if len(text) >= 8 else "，"
        if self.cfg.get("auto_polish", True):
            text = polish_spoken_text(text, self.cfg.get("custom_replacements"))
        return text


class FloatingHUD:
    """Minimalist Apple-style floating indicator: tiny red dot + live animated waveform bars."""

    def __init__(self) -> None:
        self.width = 56
        self.height = 24
        self.bar_layers = []
        self.bar_weights = [0.45, 0.85, 1.0, 0.75, 0.40]
        self.phase = 0.0

        screen = Cocoa.NSScreen.mainScreen().visibleFrame()
        x = screen.origin.x + (screen.size.width - self.width) / 2
        y = screen.origin.y + 32

        style = (
            Cocoa.NSWindowStyleMaskBorderless
            | Cocoa.NSWindowStyleMaskNonactivatingPanel
        )
        self.panel = Cocoa.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            Cocoa.NSMakeRect(x, y, self.width, self.height),
            style,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        self.panel.setLevel_(Cocoa.NSFloatingWindowLevel)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(Cocoa.NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setIgnoresMouseEvents_(True)
        self.panel.setCollectionBehavior_(
            Cocoa.NSWindowCollectionBehaviorCanJoinAllSpaces
            | Cocoa.NSWindowCollectionBehaviorFullScreenAuxiliary
        )

        content = Cocoa.NSView.alloc().initWithFrame_(
            Cocoa.NSMakeRect(0, 0, self.width, self.height)
        )
        content.setWantsLayer_(True)
        root = content.layer()
        root.setBackgroundColor_(
            Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                0.08, 0.09, 0.11, 0.86
            ).CGColor()
        )
        root.setCornerRadius_(12.0)
        root.setBorderWidth_(0.8)
        root.setBorderColor_(
            Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                1.0, 1.0, 1.0, 0.16
            ).CGColor()
        )

        # Tiny 6px Apple-red dot on the left
        dot = Quartz.CALayer.layer()
        dot.setFrame_(Cocoa.NSMakeRect(10, 9, 6, 6))
        dot.setCornerRadius_(3.0)
        dot.setBackgroundColor_(
            Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                1.0, 0.23, 0.19, 1.0
            ).CGColor()
        )
        root.addSublayer_(dot)

        # 5 crisp minimalist vertical waveform bars on the right
        bar_x0 = 23
        bar_w = 2.2
        bar_gap = 4.6
        for i in range(5):
            bar = Quartz.CALayer.layer()
            h = 4.0
            bar.setFrame_(Cocoa.NSMakeRect(bar_x0 + i * bar_gap, (self.height - h) / 2, bar_w, h))
            bar.setCornerRadius_(1.1)
            bar.setBackgroundColor_(
                Cocoa.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                    0.96, 0.97, 1.0, 0.92
                ).CGColor()
            )
            root.addSublayer_(bar)
            self.bar_layers.append((bar, bar_x0 + i * bar_gap, bar_w))

        self.panel.setContentView_(content)

    def show(self, status: str = "", text: str = "") -> None:
        screen = Cocoa.NSScreen.mainScreen().visibleFrame()
        x = screen.origin.x + (screen.size.width - self.width) / 2
        y = screen.origin.y + 32
        self.panel.setFrameOrigin_(Cocoa.NSMakePoint(x, y))
        self.set_level(0.05)
        self.panel.orderFrontRegardless()

    def set_level(self, level: float) -> None:
        import math
        self.phase += 0.55
        amp = min(1.0, max(0.0, level))
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        for i, (bar, bx, bw) in enumerate(self.bar_layers):
            wave = 0.5 + 0.5 * math.sin(self.phase + i * 1.15)
            h = 3.5 + (11.0 * amp * self.bar_weights[i] * (0.45 + 0.55 * wave))
            h = max(3.5, min(14.5, h))
            bar.setFrame_(Cocoa.NSMakeRect(bx, (self.height - h) / 2.0, bw, h))
        Quartz.CATransaction.commit()

    def update(self, status: str = "", text: str = "") -> None:
        pass

    def hide(self) -> None:
        self.panel.orderOut_(None)


class SettingsWindowController(NSObject):
    """Native macOS visual settings panel so the user can tune everything without code."""

    def initWithApp_(self, app_delegate):
        self = objc.super(SettingsWindowController, self).init()
        if self is None:
            return None
        self.app_delegate = app_delegate
        self.window = None
        self._build_window()
        return self

    def _build_window(self) -> None:
        w, h = 440, 385
        style = (
            Cocoa.NSWindowStyleMaskTitled
            | Cocoa.NSWindowStyleMaskClosable
            | Cocoa.NSWindowStyleMaskMiniaturizable
        )
        self.window = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            Cocoa.NSMakeRect(0, 0, w, h),
            style,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_("本地实时语音输入 · 设置面板")
        self.window.setReleasedWhenClosed_(False)
        self.window.center()

        cv = self.window.contentView()

        def add_label(text: str, x: float, y: float, width: float = 120, bold: bool = False):
            lbl = Cocoa.NSTextField.labelWithString_(text)
            lbl.setFrame_(Cocoa.NSMakeRect(x, y, width, 22))
            if bold:
                lbl.setFont_(Cocoa.NSFont.boldSystemFontOfSize_(13.0))
            cv.addSubview_(lbl)
            return lbl

        # Title subtitle
        sub = Cocoa.NSTextField.labelWithString_("纯本地离线实时流式识别 · 自动加标点 · 零上传")
        sub.setFrame_(Cocoa.NSMakeRect(24, h - 38, w - 48, 20))
        sub.setFont_(Cocoa.NSFont.systemFontOfSize_(12.0))
        sub.setTextColor_(Cocoa.NSColor.secondaryLabelColor())
        cv.addSubview_(sub)

        # Hotkey
        add_label("触发快捷键：", 24, h - 78)
        self.hotkey_field = Cocoa.NSTextField.alloc().initWithFrame_(Cocoa.NSMakeRect(136, h - 80, 276, 24))
        self.hotkey_field.setPlaceholderString_("例如 ctrl+shift+r")
        cv.addSubview_(self.hotkey_field)

        # Microphone dropdown
        add_label("优先麦克风：", 24, h - 118)
        self.mic_popup = Cocoa.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            Cocoa.NSMakeRect(134, h - 122, 280, 26), False
        )
        cv.addSubview_(self.mic_popup)

        # Pause silence slider
        add_label("停顿加标点：", 24, h - 158)
        self.silence_slider = Cocoa.NSSlider.alloc().initWithFrame_(Cocoa.NSMakeRect(136, h - 160, 210, 22))
        self.silence_slider.setMinValue_(0.6)
        self.silence_slider.setMaxValue_(2.0)
        self.silence_slider.setTarget_(self)
        self.silence_slider.setAction_("sliderChanged:")
        cv.addSubview_(self.silence_slider)
        self.silence_val_label = add_label("1.05 秒", 354, h - 158, 65)

        # Checkboxes
        self.chk_direct = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(24, h - 198, 390, 22))
        self.chk_direct.setButtonType_(Cocoa.NSButtonTypeSwitch)
        self.chk_direct.setTitle_("边说边直接在当前输入框实时出字（取消则停顿后分段上屏）")
        cv.addSubview_(self.chk_direct)

        self.chk_hud = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(24, h - 228, 390, 22))
        self.chk_hud.setButtonType_(Cocoa.NSButtonTypeSwitch)
        self.chk_hud.setTitle_("录音时在屏幕底部显示「小红点 + 实时音波」提示胶囊")
        cv.addSubview_(self.chk_hud)

        self.chk_polish = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(24, h - 258, 390, 22))
        self.chk_polish.setButtonType_(Cocoa.NSButtonTypeSwitch)
        self.chk_polish.setTitle_("开启语音自动润色（零内存去口水词、去口吃、修正易错字）")
        cv.addSubview_(self.chk_polish)

        # Status notice
        self.tip_label = Cocoa.NSTextField.labelWithString_("提示：点「保存并生效」后无需重启，立刻生效。")
        self.tip_label.setFrame_(Cocoa.NSMakeRect(24, 62, w - 48, 20))
        self.tip_label.setFont_(Cocoa.NSFont.systemFontOfSize_(11.5))
        self.tip_label.setTextColor_(Cocoa.NSColor.secondaryLabelColor())
        cv.addSubview_(self.tip_label)

        # Buttons
        btn_toggle = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(24, 18, 118, 32))
        btn_toggle.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_toggle.setTitle_("开始 / 停止录音")
        btn_toggle.setTarget_(self)
        btn_toggle.setAction_("onToggleClick:")
        cv.addSubview_(btn_toggle)

        btn_assist = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(150, 18, 128, 32))
        btn_assist.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_assist.setTitle_("💬 迷你小对话框")
        btn_assist.setTarget_(self)
        btn_assist.setAction_("onOpenAssistantClick:")
        cv.addSubview_(btn_assist)

        btn_save = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(w - 144, 18, 120, 32))
        btn_save.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_save.setKeyEquivalent_("\r")
        btn_save.setTitle_("保存并生效")
        btn_save.setTarget_(self)
        btn_save.setAction_("onSaveClick:")
        cv.addSubview_(btn_save)

    def refresh_and_show(self) -> None:
        cfg = self.app_delegate.cfg
        self.hotkey_field.setStringValue_(str(cfg.get("hotkey", "ctrl+shift+r")))

        self.mic_popup.removeAllItems()
        self.mic_popup.addItemWithTitle_("自动（优先 Remote Buddy Mic）")
        for name in list_input_devices():
            self.mic_popup.addItemWithTitle_(name)
        pref = cfg.get("preferred_mic", "")
        if pref:
            idx = self.mic_popup.indexOfItemWithTitle_(pref)
            if idx >= 0:
                self.mic_popup.selectItemAtIndex_(idx)
            else:
                self.mic_popup.addItemWithTitle_(pref)
                self.mic_popup.selectItemWithTitle_(pref)
        else:
            self.mic_popup.selectItemAtIndex_(0)

        sec = float(cfg.get("endpoint_silence_sec", 1.05))
        self.silence_slider.setDoubleValue_(sec)
        self.silence_val_label.setStringValue_(f"{sec:.2f} 秒")

        self.chk_direct.setState_(Cocoa.NSControlStateValueOn if cfg.get("live_direct_mode", True) else Cocoa.NSControlStateValueOff)
        self.chk_hud.setState_(Cocoa.NSControlStateValueOn if cfg.get("show_indicator", True) else Cocoa.NSControlStateValueOff)
        self.chk_polish.setState_(Cocoa.NSControlStateValueOn if cfg.get("auto_polish", True) else Cocoa.NSControlStateValueOff)
        self.tip_label.setStringValue_("提示：点「保存并生效」后无需重启，立刻生效。")

        Cocoa.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def sliderChanged_(self, sender) -> None:
        val = round(self.silence_slider.doubleValue(), 2)
        self.silence_val_label.setStringValue_(f"{val:.2f} 秒")

    def onToggleClick_(self, sender) -> None:
        self.app_delegate._toggle_recording()

    def onOpenAssistantClick_(self, sender) -> None:
        self.app_delegate.menuOpenAssistant_(None)

    def onSaveClick_(self, sender) -> None:
        hotkey = self.hotkey_field.stringValue().strip().lower() or "ctrl+shift+r"
        mic_title = self.mic_popup.titleOfSelectedItem()
        preferred_mic = "" if mic_title.startswith("自动（") else mic_title
        silence_sec = round(float(self.silence_slider.doubleValue()), 2)
        live_direct = self.chk_direct.state() == Cocoa.NSControlStateValueOn
        show_hud = self.chk_hud.state() == Cocoa.NSControlStateValueOn
        auto_polish = self.chk_polish.state() == Cocoa.NSControlStateValueOn

        new_cfg = dict(self.app_delegate.cfg)
        old_silence = float(new_cfg.get("endpoint_silence_sec", 1.05))
        new_cfg.update({
            "hotkey": hotkey,
            "preferred_mic": preferred_mic,
            "endpoint_silence_sec": silence_sec,
            "live_direct_mode": live_direct,
            "show_indicator": show_hud,
            "auto_polish": auto_polish,
        })
        save_config(new_cfg)
        self.app_delegate.apply_new_config(new_cfg, reload_engine=(abs(silence_sec - old_silence) > 0.01))
        self.tip_label.setStringValue_("✅ 已保存并立即生效！")


class MiniAssistantController(NSObject):
    """Lightweight built-in assistant dialog: keyless free web search + local text polish + quick math."""

    def initWithApp_(self, app_delegate):
        self = objc.super(MiniAssistantController, self).init()
        if self is None:
            return None
        self.app_delegate = app_delegate
        self.window = None
        self.last_top_url = ""
        self._build_window()
        return self

    def _build_window(self) -> None:
        w, h = 560, 440
        style = (
            Cocoa.NSWindowStyleMaskTitled
            | Cocoa.NSWindowStyleMaskClosable
            | Cocoa.NSWindowStyleMaskMiniaturizable
            | Cocoa.NSWindowStyleMaskResizable
        )
        self.window = Cocoa.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            Cocoa.NSMakeRect(0, 0, w, h),
            style,
            Cocoa.NSBackingStoreBuffered,
            False,
        )
        self.window.setTitle_("本地实时语音 · 迷你小对话框（免费免 Key）")
        self.window.setReleasedWhenClosed_(False)
        self.window.setLevel_(Cocoa.NSFloatingWindowLevel)
        self.window.center()

        cv = self.window.contentView()

        tip = Cocoa.NSTextField.labelWithString_("点下方输入框后可直接按遥控器语音键说话，或键盘输入（支持免费联网查资料、本地润色、算式速算）：")
        tip.setFrame_(Cocoa.NSMakeRect(18, h - 34, w - 36, 18))
        tip.setFont_(Cocoa.NSFont.systemFontOfSize_(11.5))
        tip.setTextColor_(Cocoa.NSColor.secondaryLabelColor())
        cv.addSubview_(tip)

        self.input_field = Cocoa.NSTextField.alloc().initWithFrame_(Cocoa.NSMakeRect(18, h - 68, w - 36, 28))
        self.input_field.setPlaceholderString_("说点什么或输入问题，例如：今天金价多少 / 1280*0.85 / 粘贴一段话点润色…")
        self.input_field.setFont_(Cocoa.NSFont.systemFontOfSize_(14.0))
        cv.addSubview_(self.input_field)

        # Action row
        btn_search = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(18, h - 108, 126, 30))
        btn_search.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_search.setKeyEquivalent_("\r")
        btn_search.setTitle_("🌐 免费搜网页")
        btn_search.setTarget_(self)
        btn_search.setAction_("onSearchClick:")
        cv.addSubview_(btn_search)

        btn_polish = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(152, h - 108, 114, 30))
        btn_polish.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_polish.setTitle_("✨ 本地润色")
        btn_polish.setTarget_(self)
        btn_polish.setAction_("onPolishClick:")
        cv.addSubview_(btn_polish)

        btn_open_url = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(274, h - 108, 134, 30))
        btn_open_url.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_open_url.setTitle_("🔗 浏览器打开首条")
        btn_open_url.setTarget_(self)
        btn_open_url.setAction_("onOpenTopUrl:")
        cv.addSubview_(btn_open_url)

        btn_copy = Cocoa.NSButton.alloc().initWithFrame_(Cocoa.NSMakeRect(w - 134, h - 108, 116, 30))
        btn_copy.setBezelStyle_(Cocoa.NSBezelStyleRounded)
        btn_copy.setTitle_("📋 复制结果")
        btn_copy.setTarget_(self)
        btn_copy.setAction_("onCopyResult:")
        cv.addSubview_(btn_copy)

        # Scrollable output view
        scroll = Cocoa.NSScrollView.alloc().initWithFrame_(Cocoa.NSMakeRect(18, 18, w - 36, h - 138))
        scroll.setHasVerticalScroller_(True)
        scroll.setBorderType_(Cocoa.NSBezelBorder)
        scroll.setAutoresizingMask_(Cocoa.NSViewWidthSizable | Cocoa.NSViewHeightSizable)

        self.output_view = Cocoa.NSTextView.alloc().initWithFrame_(Cocoa.NSMakeRect(0, 0, w - 54, h - 142))
        self.output_view.setEditable_(True)
        self.output_view.setFont_(Cocoa.NSFont.systemFontOfSize_(13.5))
        self.output_view.setString_(
            "就绪！使用小贴士：\n"
            "1. 在上方输入或语音说出想查的内容，回车或点「🌐 免费搜网页」即可免 API Key 联网检索摘要；\n"
            "2. 输入算式（如 1280 * 0.85）回车可秒出本地计算结果；\n"
            "3. 输入口语文字点「✨ 本地润色」，零内存自动去口水词、去口吃、修常用错字并加标点。"
        )
        scroll.setDocumentView_(self.output_view)
        cv.addSubview_(scroll)

    def show_panel(self) -> None:
        Cocoa.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)
        self.window.makeFirstResponder_(self.input_field)

    def set_output(self, text: str) -> None:
        self.output_view.setString_(text)

    def onPolishClick_(self, sender) -> None:
        raw = self.input_field.stringValue().strip()
        if not raw:
            self.set_output("请先在上方输入框说一句话或输入需要润色的文字。")
            return
        if self.app_delegate.engine is not None:
            polished = self.app_delegate.engine.add_punctuation(raw, is_final=True)
            polished = polish_spoken_text(polished, self.app_delegate.cfg.get("custom_replacements"))
        else:
            polished = polish_spoken_text(raw, self.app_delegate.cfg.get("custom_replacements"))
        self.set_output(f"【润色结果】\n{polished}")

    def onSearchClick_(self, sender) -> None:
        q = self.input_field.stringValue().strip()
        if not q:
            self.set_output("请先输入或语音说出要查询的内容。")
            return
        math_res = safe_eval_math(q)
        if math_res:
            self.set_output(f"【本地速算】\n{math_res}")
            return
        self.set_output(f"正在免费联网查询：「{q}」…")

        def _worker():
            items = free_web_search(q, max_results=5)
            if not items:
                msg = f"未查到「{q}」的网页摘要（请检查网络连接，或点下方按钮直接在浏览器搜索）。"
                top_url = f"https://cn.bing.com/search?q={urllib.parse.quote(q)}"
            else:
                lines = [f"【联网查询：{q}】\n"]
                for i, it in enumerate(items, 1):
                    lines.append(f"{i}. {it['title']}")
                    if it.get("snippet"):
                        lines.append(f"   {it['snippet']}")
                    lines.append(f"   {it['url']}\n")
                msg = "\n".join(lines)
                top_url = items[0]["url"]
            self.app_delegate.ui_queue.put(("assistant_result", (msg, top_url)))

        threading.Thread(target=_worker, daemon=True).start()

    def onOpenTopUrl_(self, sender) -> None:
        url_str = self.last_top_url
        if not url_str:
            q = self.input_field.stringValue().strip()
            if q:
                url_str = f"https://cn.bing.com/search?q={urllib.parse.quote(q)}"
        if url_str:
            Cocoa.NSWorkspace.sharedWorkspace().openURL_(Cocoa.NSURL.URLWithString_(url_str))

    def onCopyResult_(self, sender) -> None:
        txt = self.output_view.string()
        if txt:
            pb = Cocoa.NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setString_forType_(txt, Cocoa.NSPasteboardTypeString)


class LiveVoiceApp(NSObject):
    def init(self):
        self = objc.super(LiveVoiceApp, self).init()
        if self is None:
            return None
        self.cfg = load_config()
        self.hotkey_spec = parse_hotkey(self.cfg.get("hotkey", "ctrl+shift+r"))
        self.assistant_hotkey_spec = parse_hotkey(self.cfg.get("assistant_hotkey", "ctrl+shift+space"))
        self.engine = None
        self.hud = None
        self.settings_wc = None
        self.assistant_wc = None
        self.recording = False
        self.show_hud = bool(self.cfg.get("show_indicator", True))
        self.live_direct_mode = bool(self.cfg.get("live_direct_mode", True))
        self.saved_clipboard = None
        self.audio_queue: queue.Queue = queue.Queue()
        self.ui_queue: queue.Queue = queue.Queue()
        self.stream = None
        self.worker_thread = None
        self.stop_event = threading.Event()
        self.last_toggle_ts = 0.0
        self.collected_segments: list[str] = []
        self.status_item = None
        self.menu_status = None
        self.menu_mode = None
        return self

    def applicationDidFinishLaunching_(self, notification) -> None:
        self.hud = FloatingHUD()
        self.settings_wc = SettingsWindowController.alloc().initWithApp_(self)
        self.assistant_wc = MiniAssistantController.alloc().initWithApp_(self)
        self._setup_menubar()

        # SIGUSR1 opens the Settings Panel (used when user double-clicks the .app icon)
        def _on_sigusr1(signum, frame):
            self.ui_queue.put(("open_settings", None))

        signal.signal(signal.SIGUSR1, _on_sigusr1)

        # Load models in background so menubar appears immediately
        threading.Thread(target=self._init_models, daemon=True).start()

        # Start global CGEventTap for Ctrl+Shift+R
        threading.Thread(target=self._start_hotkey_tap, daemon=True).start()

        # Poll UI queue on main thread every 15ms
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.015, self, "pollUI:", None, True
        )

    def _setup_menubar(self) -> None:
        bar = Cocoa.NSStatusBar.systemStatusBar()
        self.status_item = bar.statusItemWithLength_(Cocoa.NSVariableStatusItemLength)
        self.status_item.button().setTitle_("⏳")

        menu = Cocoa.NSMenu.alloc().init()
        self.menu_status = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "正在加载本地模型…", None, ""
        )
        self.menu_status.setEnabled_(False)
        menu.addItem_(self.menu_status)
        menu.addItem_(Cocoa.NSMenuItem.separatorItem())

        toggle_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "开始 / 结束语音输入 (Ctrl+Shift+R)", "menuToggle:", ""
        )
        toggle_item.setTarget_(self)
        menu.addItem_(toggle_item)

        assistant_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "💬 打开迷你小对话框… (Ctrl+Shift+Space)", "menuOpenAssistant:", ""
        )
        assistant_item.setTarget_(self)
        menu.addItem_(assistant_item)

        settings_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "打开设置面板…", "menuOpenSettings:", ","
        )
        settings_item.setTarget_(self)
        menu.addItem_(settings_item)

        self.menu_mode = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "✓ 边说边直接进框（无浮窗）", "menuSwitchMode:", ""
        )
        self.menu_mode.setTarget_(self)
        menu.addItem_(self.menu_mode)

        menu.addItem_(Cocoa.NSMenuItem.separatorItem())
        quit_item = Cocoa.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "退出本地语音输入", "menuQuit:", "q"
        )
        quit_item.setTarget_(self)
        menu.addItem_(quit_item)

        self.status_item.setMenu_(menu)

    def _init_models(self) -> None:
        try:
            self.engine = SpeechEngine(self.cfg)
            self.ui_queue.put(("ready", None))
        except Exception as e:
            log(f"模型加载失败: {e}")
            self.ui_queue.put(("error", str(e)))

    def _start_hotkey_tap(self) -> None:
        mask = Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)

        def callback(proxy, event_type, event, refcon):
            if event_type == Quartz.kCGEventTapDisabledByTimeout:
                Quartz.CGEventTapEnable(tap, True)
                return event
            if event_type == Quartz.kCGEventKeyDown:
                target_kc, need_ctrl, need_shift, need_opt, need_cmd = self.hotkey_spec
                keycode = Quartz.CGEventGetIntegerValueField(
                    event, Quartz.kCGKeyboardEventKeycode
                )
                flags = Quartz.CGEventGetFlags(event)
                has_ctrl = bool(flags & Quartz.kCGEventFlagMaskControl)
                has_shift = bool(flags & Quartz.kCGEventFlagMaskShift)
                has_cmd = bool(flags & Quartz.kCGEventFlagMaskCommand)
                has_opt = bool(flags & Quartz.kCGEventFlagMaskAlternate)
                if (
                    keycode == target_kc
                    and has_ctrl == need_ctrl
                    and has_shift == need_shift
                    and has_cmd == need_cmd
                    and has_opt == need_opt
                ):
                    now = time.monotonic()
                    if now - self.last_toggle_ts >= DEBOUNCE_SEC:
                        self.last_toggle_ts = now
                        self.ui_queue.put(("toggle", None))
                    return None  # Swallow hotkey so active app doesn't see it
                akc, actrl, ashift, aopt, acmd = self.assistant_hotkey_spec
                if (
                    keycode == akc
                    and has_ctrl == actrl
                    and has_shift == ashift
                    and has_cmd == acmd
                    and has_opt == aopt
                ):
                    self.ui_queue.put(("open_assistant", None))
                    return None
            return event

        tap = None
        prompted = False
        while tap is None:
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault,
                mask,
                callback,
                None,
            )
            if tap is None:
                if not prompted:
                    prompted = True
                    log("等待授予辅助功能权限（授予后将自动生效）…")
                    self.ui_queue.put(("tap_failed", None))
                    try:
                        import ctypes
                        app_svc = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
                        app_svc.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
                        app_svc.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
                        opts = Cocoa.NSDictionary.dictionaryWithObject_forKey_(True, "AXTrustedCheckOptionPrompt")
                        app_svc.AXIsProcessTrustedWithOptions(objc.pyobjc_id(opts))
                    except Exception:
                        pass
                time.sleep(2.0)
        log("全局快捷键监听已启动 (Control + Shift + R)")
        self.ui_queue.put(("ready", None))
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(loop, source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        Quartz.CFRunLoopRun()

    def menuToggle_(self, sender) -> None:
        self._toggle_recording()

    def menuOpenSettings_(self, sender) -> None:
        if self.settings_wc is not None:
            self.settings_wc.refresh_and_show()

    def menuOpenAssistant_(self, sender) -> None:
        if self.assistant_wc is not None:
            self.assistant_wc.show_panel()

    def apply_new_config(self, new_cfg: dict, reload_engine: bool = False) -> None:
        self.cfg = new_cfg
        self.hotkey_spec = parse_hotkey(new_cfg.get("hotkey", "ctrl+shift+r"))
        self.assistant_hotkey_spec = parse_hotkey(new_cfg.get("assistant_hotkey", "ctrl+shift+space"))
        self.live_direct_mode = bool(new_cfg.get("live_direct_mode", True))
        self.show_hud = bool(new_cfg.get("show_indicator", True))
        if self.engine is not None:
            self.engine.cfg = new_cfg
        title = "✓ 边说边直接进框（无浮窗）" if self.live_direct_mode else "✓ 停顿分段进框（无浮窗）"
        self.menu_mode.setTitle_(title)
        log(f"配置已热更新: hotkey={new_cfg.get('hotkey')}, mic={new_cfg.get('preferred_mic') or 'auto'}, silence={new_cfg.get('endpoint_silence_sec')}s")
        if reload_engine:
            threading.Thread(target=self._init_models, daemon=True).start()

    def menuSwitchMode_(self, sender) -> None:
        self.live_direct_mode = not self.live_direct_mode
        title = "✓ 边说边直接进框（无浮窗）" if self.live_direct_mode else "✓ 停顿分段进框（无浮窗）"
        self.menu_mode.setTitle_(title)
        log(f"切换上屏模式: live_direct_mode={self.live_direct_mode}")

    def menuQuit_(self, sender) -> None:
        if self.recording:
            self._stop_recording(paste_remaining=False)
        Cocoa.NSApp.terminate_(None)

    def pollUI_(self, timer) -> None:
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "ready":
                self.status_item.button().setTitle_("🎙️")
                self.menu_status.setTitle_("就绪 · 按遥控器语音键或 Ctrl+Shift+R")
            elif kind == "error":
                self.status_item.button().setTitle_("⚠️")
                self.menu_status.setTitle_(f"模型加载失败: {payload}")
            elif kind == "tap_failed":
                self.menu_status.setTitle_("缺少辅助功能权限，快捷键未生效")
            elif kind == "toggle":
                self._toggle_recording()
            elif kind == "open_settings":
                if self.settings_wc is not None:
                    self.settings_wc.refresh_and_show()
            elif kind == "open_assistant":
                if self.assistant_wc is not None:
                    self.assistant_wc.show_panel()
            elif kind == "assistant_result":
                msg, top_url = payload
                if self.assistant_wc is not None:
                    self.assistant_wc.last_top_url = top_url
                    self.assistant_wc.set_output(msg)
            elif kind == "hud_level":
                if self.recording and self.show_hud:
                    self.hud.set_level(payload)
            elif kind == "hud_update":
                status, text = payload
                if self.recording and self.show_hud:
                    self.hud.update(status, text)
            elif kind == "live_diff":
                prev_text, new_text = payload
                apply_live_diff(prev_text, new_text)
            elif kind == "paste":
                paste_text_raw(payload)
            elif kind == "stopped":
                if self.show_hud:
                    self.hud.hide()
                self._restore_clipboard()
                self.status_item.button().setTitle_("🎙️")
                self.menu_status.setTitle_("就绪 · 按遥控器语音键或 Ctrl+Shift+R")

    def _toggle_recording(self) -> None:
        if self.engine is None:
            log("模型尚未加载完成，忽略触发")
            return
        if self.recording:
            self._stop_recording(paste_remaining=True)
        else:
            self._start_recording()

    def _save_clipboard(self) -> None:
        try:
            pb = Cocoa.NSPasteboard.generalPasteboard()
            self.saved_clipboard = pb.stringForType_(Cocoa.NSPasteboardTypeString)
        except Exception:
            self.saved_clipboard = None

    def _restore_clipboard(self) -> None:
        saved = self.saved_clipboard
        self.saved_clipboard = None
        if saved is None:
            return

        def _do():
            time.sleep(0.25)
            try:
                pb = Cocoa.NSPasteboard.generalPasteboard()
                pb.clearContents()
                pb.setString_forType_(saved, Cocoa.NSPasteboardTypeString)
            except Exception:
                pass

        threading.Thread(target=_do, daemon=True).start()

    def _start_recording(self) -> None:
        self.recording = True
        self.stop_event.clear()
        self.collected_segments = []
        self._save_clipboard()
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                break

        self.status_item.button().setTitle_("🔴")
        mode_desc = "边说边进框" if self.live_direct_mode else "停顿分段进框"
        self.menu_status.setTitle_(f"正在录音 ({mode_desc})")
        if self.show_hud:
            self.hud.show(f"🔴 正在聆听（{mode_desc}）", "请开始说话…")

        self.worker_thread = threading.Thread(target=self._recognition_loop, daemon=True)
        self.worker_thread.start()

    def _stop_recording(self, paste_remaining: bool = True) -> None:
        if not self.recording:
            return
        self.recording = False
        self.stop_event.set()
        log("停止录音")

    def _recognition_loop(self) -> None:
        dev_idx, dev_name, src_sr = pick_input_device(self.cfg.get("preferred_mic", ""))
        log(f"开始录音 | 麦克风: {dev_name} (idx={dev_idx}, sr={src_sr})")

        recognizer = self.engine.recognizer
        rec_stream = recognizer.create_stream()

        def audio_cb(indata, frames, time_info, status):
            if status:
                pass
            mono = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
            self.audio_queue.put(mono)

        try:
            with sd.InputStream(
                device=dev_idx,
                channels=1,
                samplerate=src_sr,
                dtype="float32",
                blocksize=int(src_sr * 0.04),
                callback=audio_cb,
            ):
                committed_in_box = ""
                last_partial = ""
                last_push_ts = 0.0
                while not self.stop_event.is_set():
                    try:
                        chunk = self.audio_queue.get(timeout=0.05)
                    except queue.Empty:
                        continue

                    rms = float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0
                    self.ui_queue.put(("hud_level", min(1.0, rms * 14.0)))
                    samples_16k = resample_to_16k(chunk, src_sr)
                    rec_stream.accept_waveform(TARGET_SAMPLE_RATE, samples_16k)

                    while recognizer.is_ready(rec_stream):
                        recognizer.decode_stream(rec_stream)

                    partial = normalize_chinese_punct(recognizer.get_result(rec_stream))
                    now = time.monotonic()
                    if partial and partial != last_partial:
                        last_partial = partial
                        if self.live_direct_mode and (now - last_push_ts >= 0.06):
                            self.ui_queue.put(("live_diff", (committed_in_box, partial)))
                            committed_in_box = partial
                            last_push_ts = now

                    if recognizer.is_endpoint(rec_stream):
                        if partial:
                            final_seg = self.engine.add_punctuation(partial, is_final=True)
                            log(f"[停顿分段] {final_seg}")
                            if self.live_direct_mode:
                                self.ui_queue.put(("live_diff", (committed_in_box, final_seg)))
                            else:
                                self.ui_queue.put(("paste", final_seg))
                            self.collected_segments.append(final_seg)
                        committed_in_box = ""
                        last_partial = ""
                        recognizer.reset(rec_stream)

                # Flush remaining audio after stop
                tail_silence = np.zeros(int(TARGET_SAMPLE_RATE * 0.4), dtype=np.float32)
                rec_stream.accept_waveform(TARGET_SAMPLE_RATE, tail_silence)
                rec_stream.input_finished()
                while recognizer.is_ready(rec_stream):
                    recognizer.decode_stream(rec_stream)

                tail = normalize_chinese_punct(recognizer.get_result(rec_stream))
                if tail:
                    final_tail = self.engine.add_punctuation(tail, is_final=True)
                    log(f"[结束尾段] {final_tail}")
                    if self.live_direct_mode:
                        self.ui_queue.put(("live_diff", (committed_in_box, final_tail)))
                    else:
                        self.ui_queue.put(("paste", final_tail))
                elif committed_in_box:
                    final_tail = self.engine.add_punctuation(committed_in_box, is_final=True)
                    if final_tail != committed_in_box:
                        self.ui_queue.put(("live_diff", (committed_in_box, final_tail)))
        except Exception as e:
            log(f"录音/识别异常: {e}")
        finally:
            self.ui_queue.put(("stopped", None))


def main() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = Cocoa.NSApplication.sharedApplication()
    app.setActivationPolicy_(Cocoa.NSApplicationActivationPolicyAccessory)
    delegate = LiveVoiceApp.alloc().init()
    app.setDelegate_(delegate)
    log("本地实时语音输入程序启动")
    app.run()


if __name__ == "__main__":
    main()
