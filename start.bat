@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist "Steam倒余额助手.exe" (
  start "" "Steam倒余额助手.exe"
  exit /b 0
)

if not exist ".venv\Scripts\python.exe" (
  echo [Steam 倒余额助手] 首次启动，正在创建运行环境...
  python -m venv .venv
  if errorlevel 1 (
    echo 创建虚拟环境失败，请确认已安装 Python 3.10+。
    pause
    exit /b 1
  )
  echo [Steam 倒余额助手] 正在安装依赖包...
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo 依赖安装失败，请检查网络连接。
    pause
    exit /b 1
  )
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" desktop_app.py
) else (
  ".venv\Scripts\python.exe" desktop_app.py
)
