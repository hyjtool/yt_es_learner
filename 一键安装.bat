@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具 - 一键安装

echo ============================================================
echo   YouTube 西英全文字幕提取工具 - 一键安装
echo ============================================================
echo.

set "PY="

echo [0/4] 正在查找本机可用的 Python ...

where py >nul 2>nul
if not errorlevel 1 (
    for %%V in (-3.12 -3.13 -3.11 -3.10 -3) do (
        if not defined PY (
            py %%V -c "import sys" >nul 2>nul
            if not errorlevel 1 set "PY=py %%V"
        )
    )
)

if not defined PY call :probe "%LOCALAPPDATA%\Python\bin\python.exe"
if not defined PY call :probe "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY call :probe "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY call :probe "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY call :probe "%ProgramFiles%\Python313\python.exe"
if not defined PY call :probe "%ProgramFiles%\Python312\python.exe"
if not defined PY call :probe "%ProgramFiles%\Python311\python.exe"
if not defined PY call :probe "C:\Python313\python.exe"
if not defined PY call :probe "C:\Python312\python.exe"

if not defined PY for /d %%D in ("%LOCALAPPDATA%\Python\pythoncore-*") do (
    if not defined PY call :probe "%%~fD\python.exe"
)
if not defined PY for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if not defined PY call :probe "%%~fD\python.exe"
)

if not defined PY call :probe_from_path

if not defined PY goto no_python

echo 使用 Python: %PY%
call :run %PY% -c "import sys; print('Python', sys.version.split()[0])"
if errorlevel 1 goto no_python

echo.
if not exist ".venv\Scripts\python.exe" goto create_venv
echo [1/4] .venv 已存在，跳过创建。
goto venv_ready

:create_venv
echo [1/4] 正在创建独立运行环境 .venv ...
call :run %PY% -m venv .venv
if errorlevel 1 goto venv_failed

:venv_ready
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" goto venv_failed

echo.
echo [2/4] 正在安装依赖（清华镜像）...
call :run "%VENV_PY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
call :run "%VENV_PY%" -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 goto deps_ok
echo 清华镜像安装失败，改用官方 PyPI 重试 ...
call :run "%VENV_PY%" -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation msvc-runtime
if errorlevel 1 goto deps_failed

:deps_ok
echo 依赖安装完成。

echo.
echo [3/4] 正在预下载本地标点模型（约 2GB，首次需要几分钟）...
set "HF_ENDPOINT=https://hf-mirror.com"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
call :run "%VENV_PY%" -c "import importlib.util; s=importlib.util.spec_from_file_location('yt','yt_sub_learner.py'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); assert m.get_deep_punct_model() is not None; print('model ready')"
if errorlevel 1 echo [提示] 模型未预下载成功。不影响安装，首次提取字幕时会自动重试，或降级为规则分句。

echo.
echo [4/4] 安装完成，以后双击「启动.bat」即可使用。
echo.
pause
exit /b 0

rem ================= 子过程 =================
:run
rem 在 UTF-8 代码页下执行命令（让 Python 的中文/emoji 正常显示），结束后切回 GBK
chcp 65001 >nul
%*
set "_RC=%ERRORLEVEL%"
chcp 936 >nul
exit /b %_RC%

:probe
rem 探测指定路径的 Python 是否可用（%1 为 exe 路径）
if not exist "%~1" exit /b 1
"%~1" -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
set "PY="%~1""
exit /b 0

:probe_from_path
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY (
        echo %%P | find /i "WindowsApps" >nul
        if errorlevel 1 call :probe "%%P"
    )
)
exit /b 0

:no_python
echo.
echo [错误] 没有找到可用的 Python（需要 3.10 或更高版本）。
echo        请到 https://www.python.org/downloads/ 下载安装，
echo        安装时务必勾选 "Add python.exe to PATH"。
echo.
pause
exit /b 1

:venv_failed
echo.
echo [错误] 创建 .venv 失败。
echo        请确认磁盘空间充足，并临时关闭杀毒软件后重试。
echo.
pause
exit /b 1

:deps_failed
echo.
echo [错误] 依赖安装失败。
echo        请检查网络连接后重新运行本脚本。
echo.
pause
exit /b 1
