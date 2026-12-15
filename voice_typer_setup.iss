; Voice Typing Installer Script for Inno Setup 6
; Compiles to VoiceTyperSetup.exe

[Setup]
AppName=Voice Typing (বাংলা ও ইংরেজি)
AppVersion=1.1.0
AppPublisher=Personal Use
AppPublisherURL=
AppSupportURL=
AppUpdatesURL=
DefaultDirName={localappdata}\VoiceTyper
DefaultGroupName=Voice Typer
OutputDir=Output
OutputBaseFilename=VoiceTyperSetup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\voice_typer.exe
LicenseFile=LICENSE.txt
InfoBeforeFile=README.txt

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
; Main executable and all dependencies from PyInstaller onedir build
Source: "dist\VoiceTyper\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; Installer-specific start/stop scripts (not the dev ones)
Source: "installer_start_voice_typer.bat"; DestDir: "{app}"; Flags: ignoreversion
Source: "installer_stop_voice_typer.bat"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; Start Menu shortcuts
Name: "{group}\Voice Typer"; Filename: "{app}\voice_typer.exe"; WorkingDir: "{app}"; Comment: "Start Voice Typing (বাংলা ও ইংরেজি)"
Name: "{group}\Uninstall Voice Typer"; Filename: "{uninstallexe}"; Comment: "Uninstall Voice Typing"

; Desktop shortcut (optional task)
Name: "{autodesktop}\Voice Typer"; Filename: "{app}\voice_typer.exe"; WorkingDir: "{app}"; Comment: "Start Voice Typing (বাংলা ও ইংরেজি)"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop icon"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "startup"; Description: "Start Voice Typer automatically on &Windows startup"; GroupDescription: "Additional options:"; Flags: unchecked

[Run]
; Offer to launch after install
Filename: "{app}\voice_typer.exe"; WorkingDir: "{app}"; Description: "Launch Voice Typer now"; Flags: postinstall nowait skipifsilent

[Registry]
; Optional: Register for Windows startup if user selects the task
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "VoiceTyper"; ValueData: """{app}\voice_typer.exe"""; Flags: uninsdeletevalue; Tasks: startup

[Code]
// Custom message for Bengali users
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpWelcome then
    WizardForm.WelcomeLabel1.Caption := 'Voice Typing (ভয়েস টাইপিং) Setup Wizard'
      + #13#10 + 'বাংলা ও ইংরেজি ভয়েস টাইপিং অ্যাপ্লিকেশন ইনস্টল করুন';
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption := 'Voice Typing successfully installed!'
      + #13#10 + 'ভয়েস টাইপিং সফলভাবে ইনস্টল হয়েছে!';
end;