@echo off
chcp 65001 >nul
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具

if not exist ".venv\Scripts\python.exe" (
    echo 尚未运行「一键安装.bat」，请先双击安装。
    pause
    exit /b 1
)
call .venv\Scripts\activate.bat
python yt_sub_learner.py
pause
