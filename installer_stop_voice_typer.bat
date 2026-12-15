@echo off
rem Stop Voice Typing (installer version)
set "DIR=%~dp0"
if exist "%DIR%app.pid" (
  for /f %%i in ('type "%DIR%app.pid"') do taskkill /PID %%i /F >nul 2>&1
  del "%DIR%app.pid" >nul 2>&1
  echo Voice Typing stopped.
) else (
  echo Not running (app.pid not found).
)
pause