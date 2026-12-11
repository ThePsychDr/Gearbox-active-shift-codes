@echo off
REM Launch_SHiFT_Finder.bat — Double-click launcher for Windows
REM Creates a local .venv on first run and opens the SHiFT Code Finder web GUI.

setlocal
cd /d "%~dp0"

echo =======================================================
echo   SHiFT Code Finder - Launching Local Web GUI
echo =======================================================

where py >nul 2>nul
if %errorlevel%==0 (
  set "PY_CMD=py -3"
) else (
  where python >nul 2>nul
  if %errorlevel%==0 (
    set "PY_CMD=python"
  ) else (
    echo.
    echo Python 3.9+ is required. Download from https://www.python.org/downloads/
    pause
    exit /b 1
  )
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating local virtual environment ^(.venv^)...
  %PY_CMD% -m venv .venv
  if errorlevel 1 (
    echo Failed to create virtual environment.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -c "import requests, bs4, lxml" >nul 2>nul
if errorlevel 1 (
  echo Installing dependencies ^(requests, beautifulsoup4, lxml^)...
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -q requests beautifulsoup4 lxml
)

".venv\Scripts\python.exe" shift_codes.py --gui %*
endlocal
