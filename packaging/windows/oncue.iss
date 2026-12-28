; Compile with Inno Setup 6.3+ through scripts/windows/build_installer.py.
#ifndef AppVersion
  #error AppVersion must come from pyproject.toml
#endif
#ifndef PayloadDir
  #error PayloadDir must identify an assembled Windows payload
#endif

[Setup]
AppId={{F51CE63E-9381-4ED8-82A1-45C29C8DB279}
AppName=OnCue
AppVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\OnCue
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\build\windows-installer
OutputBaseFilename=OnCue-{#AppVersion}-x64
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
Uninstallable=yes
CreateUninstallRegKey=yes
UninstallDisplayName=OnCue
DisableProgramGroupPage=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\OnCue"; Filename: "{app}\pythonw.exe"; Parameters: "-B ""{app}\oncue_launcher.pyw"""; WorkingDir: "{app}"
Name: "{userdesktop}\OnCue"; Filename: "{app}\pythonw.exe"; Parameters: "-B ""{app}\oncue_launcher.pyw"""; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\pythonw.exe"; Parameters: "-B ""{app}\oncue_launcher.pyw"""; WorkingDir: "{app}"; Description: "Start OnCue"; Flags: nowait postinstall skipifsilent
