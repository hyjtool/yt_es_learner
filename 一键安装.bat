@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具 - 一键安装

echo ============================================================
echo   YouTube 西英全文字幕提取工具 - 一键安装
echo ============================================================
echo.

rem ---------- 1. 查找 Python ----------
set "PY="
where py >nul 2>nul
if !errorlevel! equ 0 (
    py -3 -c "import sys" >nul 2>nul
    if !errorlevel! equ 0 set "PY=py -3"
)
if not defined PY (
    where python >nul 2>nul
    if !errorlevel! equ 0 set "PY=python"
)
if not defined PY (
    echo [错误] 未检测到 Python。
    echo 请先安装 Python 3.10 或更高版本，安装时务必勾选 "Add Python to PATH"：
    echo     https://www.python.org/downloads/
    echo 安装完成后重新双击本文件。
    echo.
    pause
    exit /b 1
)
echo 检测到 Python 命令: !PY!
!PY! -c "import sys; print('Python 版本:', sys.version.split()[0])"

rem ---------- 2. 创建独立运行环境 ----------
echo.
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] 正在创建独立运行环境 .venv ...
    !PY! -m venv .venv
    if !errorlevel! neq 0 (
        echo [错误] 创建虚拟环境失败，请确认 Python 安装完整。
        pause
        exit /b 1
    )
) else (
    echo [1/4] .venv 已存在，跳过创建。
)
call .venv\Scripts\activate.bat

rem ---------- 3. 安装依赖 ----------
echo.
echo [2/4] 正在安装依赖（使用清华镜像加速）...
python -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>nul
python -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime -i https://pypi.tuna.tsinghua.edu.cn/simple
if !errorlevel! neq 0 (
    echo 清华镜像安装失败，正在尝试官方 PyPI ...
    python -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime
)
if !errorlevel! neq 0 (
    echo [错误] 依赖安装失败，请检查网络后重试。
    pause
    exit /b 1
)
echo 依赖安装完成。

rem ---------- 4. 预下载标点模型 ----------
echo.
echo [3/4] 正在下载本地标点模型（约 1.1GB，首次需要几分钟）...
set HF_ENDPOINT=https://hf-mirror.com
set HF_HUB_DISABLE_SYMLINKS_WARNING=1
python -c "import importlib.util; s=importlib.util.spec_from_file_location('yt','yt_sub_learner.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); assert m.get_deep_punct_model() is not None; print('标点模型已就绪')"
if !errorlevel! neq 0 (
    echo [警告] 模型下载失败，不影响安装；首次运行时脚本会自动重试。
)

rem ---------- 5. 完成 ----------
echo.
echo [4/4] 安装完成！以后双击「启动.bat」即可使用。
echo.
pause
