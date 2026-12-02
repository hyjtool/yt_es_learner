@echo off
chcp 936 >nul
cd /d "%~dp0"
title YouTube 西英全文字幕提取工具

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
set "VENV_PY=%~dp0.venv\Scripts\python.exe"

if not exist "%VENV_PY%" goto need_install

call :run "%VENV_PY%" "%~dp0yt_sub_learner.py"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo [提示] 程序异常结束，请把上面的报错内容截图反馈。
echo 程序已结束。
pause
exit /b 0

:need_install
echo [提示] 还没有安装运行环境（找不到 .venv）。
echo        现在自动运行「一键安装.bat」，首次需要下载依赖，请稍等...
echo.
call "%~dp0一键安装.bat"
if not exist "%VENV_PY%" goto install_failed
echo.
echo 环境就绪，正在启动程序...
echo.
call :run "%VENV_PY%" "%~dp0yt_sub_learner.py"
echo.
echo 程序已结束。
pause
exit /b 0

:install_failed
echo.
echo [错误] 安装未完成，请查看上面的提示信息。
pause
exit /b 1

:run
rem 在 UTF-8 代码页下运行 Python（中文与 emoji 正常显示），结束后切回 GBK
chcp 65001 >nul
%*
set "_RC=%ERRORLEVEL%"
chcp 936 >nul
exit /b %_RC%
