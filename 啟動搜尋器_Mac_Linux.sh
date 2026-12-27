#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "========================================================"
echo "  全台灣公私立高中國中小 教師甄選搜尋器 GUI"
echo "========================================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[錯誤] 找不到 python3，請先安裝 Python 3.10 以上版本。"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/3] 首次啟動：正在建立獨立 Python 虛擬環境..."
  python3 -m venv .venv
fi

echo "[2/3] 檢查並安裝必要套件..."
.venv/bin/pip install -q -r requirements.txt

export PYTHONUTF8=1
export PYTHONUNBUFFERED=1
echo "[3/3] 啟動搜尋器 GUI（瀏覽器會自動開啟 http://127.0.0.1:8765，此終端機會即時顯示爬取與推播進度）..."
.venv/bin/python -u gui_app.py
