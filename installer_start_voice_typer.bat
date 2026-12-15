@echo off
rem Voice Typing launcher (installer version - uses standalone exe)
set "DIR=%~dp0"
if exist "%DIR%voice_typer.exe" (
  start "" "%DIR%voice_typer.exe"
) else (
  echo [!] voice_typer.exe not found in %DIR%
  pause
  exit /b 1
)