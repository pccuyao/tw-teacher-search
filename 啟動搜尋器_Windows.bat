@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 全台灣公私立教師甄選搜尋器 GUI

echo ========================================================
echo   全台灣公私立高中國中小 教師甄選搜尋器 GUI
echo ========================================================
echo.

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [錯誤] 找不到 Python，請先至 https://www.python.org/downloads/ 安裝 Python 3.10 以上版本
    echo        安裝時請務必勾選「Add Python to PATH」！
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] 首次啟動：正在建立獨立 Python 環境...
    python -m venv .venv
)

echo [2/3] 檢查並安裝必要套件...
".venv\Scripts\pip.exe" install -q -r requirements.txt

set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
echo [3/3] 啟動搜尋器 GUI（稍後會自動開啟瀏覽器，此黑窗會即時顯示所有爬取與推播進度）...
echo       若未自動開啟，請手動打開 http://127.0.0.1:8765
echo.
".venv\Scripts\python.exe" -u gui_app.py
pause
