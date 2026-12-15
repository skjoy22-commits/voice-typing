@echo off
echo Building Voice Typing Standalone Executable...
call .venv\Scripts\activate
python -m pip install pyinstaller
pyinstaller voice_typer.spec --clean
echo PyInstaller build complete.

echo Compiling Inno Setup installer...
set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
  set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
)
if not exist "%ISCC%" (
  set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
)
if exist "%ISCC%" (
  "%ISCC%" voice_typer_setup.iss
  echo Inno Setup compilation complete.
  echo Installer created at: Output\VoiceTyperSetup.exe
) else (
  echo [!] Inno Setup compiler (ISCC.exe) not found!
  echo Please install Inno Setup 6 from https://jrsoftware.org/isinfo.php
)
pause