; Inno Setup script for the Windows installer. Built in CI after PyInstaller:
;   iscc /DAppVersion=1.0.0 packaging\swiftfit.iss
; Installs per user (no admin prompt) and adds Start menu and optional
; desktop shortcuts. Your data stays in %APPDATA%\SwiftFit and is NOT removed
; on uninstall.

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6C1F3A2E-5B7D-4E2A-9C1B-3F5A7D9E2B41}
AppName=SwiftFit
AppVersion={#AppVersion}
AppPublisher=SwiftFit contributors
DefaultDirName={localappdata}\Programs\SwiftFit
DefaultGroupName=SwiftFit
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=SwiftFit-Setup-{#AppVersion}
SetupIconFile=swiftfit.ico
UninstallDisplayIcon={app}\SwiftFit.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\SwiftFit\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\SwiftFit"; Filename: "{app}\SwiftFit.exe"
Name: "{autodesktop}\SwiftFit"; Filename: "{app}\SwiftFit.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\SwiftFit.exe"; Description: "Start SwiftFit"; Flags: nowait postinstall skipifsilent
