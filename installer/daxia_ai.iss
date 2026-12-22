#define MyAppName "大侠AI A股+美股选股系统"
#define MyAppVersion "3.5.0-beta.11"
[Setup]
AppId={{A5A23E41-7E10-4DA5-91F1-32B65E80D320}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={autopf}\DaxiaAI
DefaultGroupName={#MyAppName}
OutputDir=Output
OutputBaseFilename=DaxiaAI_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayIcon={app}\DaxiaAI.exe

[Files]
Source: "..\dist\DaxiaAI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\VERSION"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{localappdata}\DaxiaAI"

[Icons]
Name: "{group}\大侠AI全球选股系统"; Filename: "{app}\DaxiaAI.exe"
Name: "{autodesktop}\大侠AI全球选股系统"; Filename: "{app}\DaxiaAI.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加快捷方式："

[Run]
Filename: "{app}\DaxiaAI.exe"; Description: "启动大侠AI全球选股系统"; Flags: postinstall nowait
