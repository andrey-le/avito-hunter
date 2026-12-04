@echo off
rem Quick start for Avito Hunter on Windows.
rem The script only runs the existing virtual environment: it never creates or
rem modifies .venv, the database, settings or data directories.
setlocal

set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

set "PYTHON=%SCRIPT_DIR%.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo [ERROR] Python virtual environment not found: .venv\Scripts\python.exe
    echo.
    echo Create it and install dependencies:
    echo   py -3.13 -m venv .venv
    echo   .venv\Scripts\Activate.ps1
    echo   python -m pip install -r requirements.txt
    echo   python -m playwright install chromium
    echo.
    echo Then run: start.bat
    exit /b 1
)

"%PYTHON%" app.py %*
exit /b %ERRORLEVEL%
