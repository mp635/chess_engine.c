; Inno Setup script: per-user install by default (no admin prompt), Start Menu entry, optional desktop icon.
; Build: iscc /DAppVer=1.2.3 kestrel.iss   (packaging/build.py does this)
#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
AppId={{8F2C4E61-3B7A-4C1D-9E55-6A0D2B7C9F13}
AppName=Kestrel
AppVersion={#AppVer}
AppVerName=Kestrel {#AppVer}
AppPublisher=Kestrel
AppPublisherURL=https://github.com/mp635/chess_engine.c
DefaultDirName={autopf}\Kestrel
DefaultGroupName=Kestrel
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\..\dist
OutputBaseFilename=Kestrel-{#AppVer}-windows-x64-setup
SetupIconFile=..\..\assets\kestrel.ico
UninstallDisplayIcon={app}\Kestrel.exe
UninstallDisplayName=Kestrel
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; an update replaces the bundled libraries completely; saved games and settings live in %APPDATA% and are kept
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\..\dist\Kestrel\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Kestrel"; Filename: "{app}\Kestrel.exe"
Name: "{autodesktop}\Kestrel"; Filename: "{app}\Kestrel.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Kestrel.exe"; Description: "{cm:LaunchProgram,Kestrel}"; Flags: nowait postinstall skipifsilent
