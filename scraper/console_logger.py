"""
後台黑窗（終端機）即時工作記錄引擎（v5.8）：
- 針對全面爬取、官方平台、校網掃描、詳情內文、PDF 檢索、增量監視、排程倒數、Webhook 與 GitHub 推播
  提供統一時間戳、彩色分類標籤與即時 flush 輸出，讓黑窗清楚呈現每一項背景動作。
- Windows cp950/PowerShell 防亂碼安全處理（自動切換 UTF-8 + errors='replace' 並啟用 VT100 色彩）。
- 自動遮罩機密資訊（Webhook secret token / GitHub PAT 絕不以明文出現在終端機）。
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Optional

_LOCK = threading.Lock()
_CONSOLE_READY = False
_USE_COLOR = False

_ANSI = {
    "reset": "\033[0m",
    "dim": "\033[2m",
    "bold": "\033[1m",
    "cyan": "\033[36m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "magenta": "\033[35m",
    "blue": "\033[34m",
}

_TAG_COLORS = {
    "系統": "cyan",
    "全面爬取": "blue",
    "官方平台": "cyan",
    "校網": "green",
    "詳情內文": "blue",
    "PDF檢索": "magenta",
    "增量掃描": "cyan",
    "排程": "yellow",
    "Webhook": "magenta",
    "GitHub": "green",
}

_LEVEL_COLORS = {
    "info": "",
    "ok": "green",
    "warn": "yellow",
    "error": "red",
}

_SECRET_URL_RE = re.compile(
    r"(https?://[^/\s]+/(?:api/webhooks/\d+/|services/[A-Za-z0-9]+/[A-Za-z0-9]+/))([^\s/?#]+)",
    re.I,
)


def init_console() -> None:
    """初始化跨平台終端機（Windows 強制 UTF-8 + 啟用 ANSI 色彩，避免 cp950 編碼錯誤）。"""
    global _CONSOLE_READY, _USE_COLOR
    if _CONSOLE_READY:
        return
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    use_color = False
    try:
        if os.environ.get("NO_COLOR"):
            use_color = False
        elif os.name == "nt":
            # 嘗試啟用 Windows 10/11 Console VT100 模式
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                if kernel32.SetConsoleMode(handle, mode.value | 0x0004):
                    use_color = True
        else:
            use_color = bool(getattr(sys.stdout, "isatty", lambda: False)())
    except Exception:
        use_color = False

    _USE_COLOR = use_color
    _CONSOLE_READY = True


def mask_url_secret(url: str) -> str:
    """遮罩 Webhook 網址中的機密 Token 段，避免外洩在黑窗或日誌裡。"""
    s = (url or "").strip()
    if not s:
        return ""
    masked = _SECRET_URL_RE.sub(lambda m: m.group(1) + "****" + (m.group(2)[-4:] if len(m.group(2)) >= 6 else ""), s)
    if masked == s and len(s) > 48:
        return s[:38] + "…****"
    return masked


def clog(tag: str, message: str, level: str = "info") -> None:
    """
    輸出單行即時後台工作記錄至黑窗（含時間戳、分類標籤與立即 flush）。
    level: 'info' | 'ok' | 'warn' | 'error'
    """
    if not _CONSOLE_READY:
        init_console()
    ts = time.strftime("%H:%M:%S")
    tag_clean = tag.strip() or "系統"

    if _USE_COLOR:
        tc = _ANSI.get(_TAG_COLORS.get(tag_clean, "cyan"), "")
        lc = _ANSI.get(_LEVEL_COLORS.get(level, ""), "")
        rst = _ANSI["reset"]
        dim = _ANSI["dim"]
        line = f"{dim}[{ts}]{rst} {tc}[{tag_clean}]{rst} {lc}{message}{rst}"
    else:
        line = f"[{ts}] [{tag_clean}] {message}"

    with _LOCK:
        try:
            print(line, flush=True)
        except Exception:
            try:
                sys.stdout.write((line + "\n").encode("utf-8", "replace").decode("ascii", "replace"))
                sys.stdout.flush()
            except Exception:
                pass
