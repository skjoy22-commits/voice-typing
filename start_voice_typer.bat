@echo off
rem Voice Typing launcher
set "DIR=%~dp0"
if not exist "%DIR%.venv\Scripts\pythonw.exe" (
  echo [!] Python venv not found. See README.md for install steps.
  pause
  exit /b 1
)
start "" "%DIR%.venv\Scripts\pythonw.exe" "%DIR%voice_typer.py"
