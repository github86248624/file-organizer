@echo off
chcp 65001 >nul
setlocal
set "PY=D:\SoftWare\Python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0recover.py"
echo.
pause
