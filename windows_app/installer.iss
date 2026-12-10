#define MyAppName "FPV Timer"
#define MyAppVersion "1.1.0"
#define MyAppPublisher "FPV Timer DIY"
#define MyAppExeName "FPVTimer.exe"

[Setup]
AppId={{B4F8B9D0-39F4-4A5C-93B6-8A41DDA1C601}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\FPV Timer
DefaultGroupName={#MyAppName}
OutputDir=..\dist
OutputBaseFilename=FPV-Timer-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=fpv_timer_icon.ico
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayIcon={app}\{#MyAppExeName}

[Files]
Source: "..\dist\FPVTimer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\FPV Timer"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\FPV Timer"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительные параметры:"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Запустить FPV Timer"; Flags: postinstall nowait skipifsilent
