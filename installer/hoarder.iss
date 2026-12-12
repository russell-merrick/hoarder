; Inno Setup script for Hoarder (per-user Windows installer, no Admin/UAC needed).
; Modeled on Nandland Studio's installer.
; Build locally or in CI after PyInstaller:
;   iscc /DMyAppVersion=0.1.0 installer/hoarder.iss

#define MyAppName "Hoarder"
#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif
#define MyAppPublisher "Russell Merrick"
#define MyAppURL "https://github.com/russell-merrick/hoarder"
#define MyAppExeName "Hoarder.exe"

[Setup]
AppId={{8E6F2C5A-4B91-4D7E-9A30-5F1B6C8D2E14}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\Hoarder
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Hoarder-Setup
SetupIconFile=..\hoarder\static\favicon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "hoarderlink"; Description: "Install Hoarder Link VST3 plugin (sync previews to DAW tempo/playhead)"; GroupDescription: "DAW Integration"

[Files]
Source: "..\dist\Hoarder\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Install bundled Hoarder Link.vst3 into per-user VST3 folder (no Admin/UAC needed) when staged.
Source: "..\bundle\windows-x64\plugins\Hoarder Link.vst3\*"; DestDir: "{localappdata}\Programs\Common\VST3\Hoarder Link.vst3"; Flags: ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist; Tasks: hoarderlink

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Flags: nowait skipifnotsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  PsCmd: String;
begin
  // Gracefully close any open Hoarder browser app window (isolated browser-profile only,
  // never touching the user's normal Edge/Chrome windows) so window placement is saved,
  // then force-close if it does not exit.
  PsCmd :=
    '-NoProfile -NonInteractive -WindowStyle Hidden -Command "' +
    '$p = Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq ''msedge.exe'' -or $_.Name -eq ''chrome.exe'') -and $_.CommandLine -like ''*Hoarder*browser-profile*'' }; ' +
    'if ($p) { ' +
    '$ids = @($p.ProcessId); ' +
    'foreach ($id in $ids) { $gp = Get-Process -Id $id -ErrorAction SilentlyContinue; if ($gp -and $gp.MainWindowHandle -ne 0) { $null = $gp.CloseMainWindow() } }; ' +
    'for ($i = 0; $i -lt 12; $i++) { if (-not (Get-Process -Id $ids -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 150 }; ' +
    'Get-Process -Id $ids -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue ' +
    '}"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), PsCmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Windowless Hoarder.exe cannot be closed via Restart Manager WM_CLOSE,
  // so terminate any running instance cleanly before overwriting files.
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := '';
end;
