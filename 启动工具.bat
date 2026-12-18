@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Find a Python interpreter that has tkinter.
set "PY="
if exist "D:\SoftWare\Python\pythonw.exe" set "PY=D:\SoftWare\Python\pythonw.exe"

if not defined PY (
    python -c "import tkinter" >nul 2>&1
    if not errorlevel 1 set "PY=pythonw.exe"
)

if not defined PY (
    echo Error: Python with tkinter was not found.
    pause
    exit /b 1
)

rem Locate the script file without hardcoding its Chinese name.
set "SCRIPT="
for %%F in ("%~dp0*.py") do set "SCRIPT=%%~fF"
if not defined SCRIPT (
    echo Error: Cannot find the script file.
    pause
    exit /b 1
)

"%PY%" "%SCRIPT%"
if errorlevel 1 (
    echo.
    echo Program exited abnormally.
    pause
)
