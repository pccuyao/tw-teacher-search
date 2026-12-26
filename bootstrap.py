"""自動檢查必要相依套件；若缺少則預設執行 pip install -r requirements.txt。"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REQUIRED_MODULES = (
    "httpx",
    "bs4",
    "lxml",
    "openpyxl",
    "xlrd",
    "chardet",
    "pypdf",
    "rich",
    "fastapi",
    "uvicorn",
    "pydantic",
)


def ensure_requirements(force: bool = False) -> None:
    if os.environ.get("TW_BUNDLED_APP") == "1":
        return
    app_dir = Path(__file__).resolve().parent
    req_file = app_dir / "requirements.txt"
    if not req_file.exists():
        return
    missing = [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]
    if not force and not missing:
        return
    print(f"[初始化] 偵測到缺少套件 ({', '.join(missing) or '強制更新'})，自動執行 pip install -r requirements.txt ...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(req_file)])
    print("[初始化] 套件安裝完成。\n")
