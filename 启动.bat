@echo off
chcp 65001 >nul
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [错误] 未找到 .venv 环境，请先双击运行「一键安装.bat」。
    echo.
    pause
    exit /b 1
)

"%VENV_PY%" "%~dp0yt_sub_learner.py"
echo.
echo 程序已结束。
pause