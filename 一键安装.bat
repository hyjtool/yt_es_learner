@echo off
chcp 65001 >nul
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具 - 一键安装

echo ============================================================
echo   YouTube 西英全文字幕提取工具 - 一键安装
echo ============================================================
echo.

set "PY="
where py >nul 2>nul
if %errorlevel% equ 0 (
    for %%V in (-3.12 -3.11 -3.13 -3) do (
        if not defined PY (
            py %%V -c "import sys" >nul 2>nul
            if !errorlevel! equ 0 set "PY=py %%V"
        )
    )
)
if not defined PY (
    where python >nul 2>nul
    if %errorlevel% equ 0 set "PY=python"
)

if not defined PY (
    echo [错误] 未检测到 Python。
    echo 请先安装 Python 3.11 或 3.12，并勾选 "Add Python to PATH"：
    echo     https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

echo 使用 Python 命令: %PY%
%PY% -c "import sys; print('Python 版本:', sys.version.split()[0])"
if %errorlevel% neq 0 (
    echo [错误] Python 无法正常执行。
    pause
    exit /b 1
)

echo.
if not exist ".venv\Scripts\python.exe" (
    echo [1/4] 正在创建独立运行环境 .venv ...
    %PY% -m venv .venv
    if %errorlevel% neq 0 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
) else (
    echo [1/4] .venv 已存在，跳过创建。
)

set "VENV_PY=%~dp0.venv\Scripts\python.exe"

echo.
echo [2/4] 正在安装依赖（使用清华镜像加速）...
"%VENV_PY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple >nul 2>nul
"%VENV_PY%" -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime -i https://pypi.tuna.tsinghua.edu.cn/simple
if %errorlevel% neq 0 (
    echo 清华镜像安装失败，正在尝试官方 PyPI ...
    "%VENV_PY%" -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime
)
if %errorlevel% neq 0 (
    echo [错误] 依赖安装失败。若当前为 Python 3.15，建议安装 Python 3.12 后重试。
    pause
    exit /b 1
)
echo 依赖安装完成。

echo.
echo [3/4] 正在下载本地标点模型（约 1.1GB，首次需要几分钟）...
set "HF_ENDPOINT=https://hf-mirror.com"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
"%VENV_PY%" -c "import importlib.util; s=importlib.util.spec_from_file_location('yt','yt_sub_learner.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); assert m.get_deep_punct_model() is not None; print('标点模型已就绪')"
if %errorlevel% neq 0 (
    echo [警告] 模型预下载未完成，不影响安装；首次提取字幕时会自动重试或回退。
)

echo.
echo [4/4] 安装完成！以后双击「启动.bat」即可使用。
echo.
pause