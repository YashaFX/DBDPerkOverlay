@echo off
chcp 65001 >nul
cd /d "%~dp0"
title DBD Perk Layer - build

rem --- 1. Python: if missing, install it via winget (built into Windows 10/11) ---
where py >nul 2>nul
if errorlevel 1 (
  echo Python not found. Installing Python 3.12 via winget...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  if errorlevel 1 (
    echo.
    echo Could not install Python automatically.
    echo Install it from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
  )
  set "PATH=%LOCALAPPDATA%\Programs\Python\Launcher;%PATH%"
)

rem --- 2. Isolated build environment ---
if not exist .venv\Scripts\python.exe py -3.12 -m venv .venv || py -3 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt pyinstaller zstandard --quiet || goto :fail
if not exist tesseract_bundle.zip python tools\fetch_tesseract.py || goto :fail

rem --- 3. Build one portable exe ---
python -m PyInstaller --noconfirm --onefile --windowed --name DBDPerkLayer --icon icon.ico --add-data "shaders;shaders" --add-data "demo;demo" --add-data "assets;assets" --add-data "icon.ico;." --add-data "tesseract_bundle.zip;." --hidden-import pystray._win32 --hidden-import overlay --hidden-import winutil --hidden-import obs_server --hidden-import matchwatch app.py || goto :fail

echo.
echo ==========================================================
echo  Done: dist\DBDPerkLayer.exe
echo  This single file can be sent to friends - no Python needed.
echo ==========================================================
explorer dist
pause
exit /b 0

:fail
echo.
echo Build failed - see messages above.
pause
exit /b 1
