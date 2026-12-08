@echo off
setlocal
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
pushd "%~dp0" || exit /b 1
python -m qq_chat_viewer %*
set "run_status=%errorlevel%"
popd
if not "%run_status%"=="0" pause
exit /b %run_status%
