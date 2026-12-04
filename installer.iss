; Inno Setup script: builds dist\FountainheadSetup.exe from dist\Fountainhead.exe (see build.bat).
; build.bat passes the real version (/DAppVer=...), from APP_VERSION in fountainhead.py
#ifndef AppVer
  #define AppVer "0.0.0"
#endif

[Setup]
AppId={{8C3E9A51-2F4B-4C7D-9E1A-6B5D3F2A1C90}
AppName=Fountainhead
AppVersion={#AppVer}
AppPublisher=Fountainhead
AppVerName=Fountainhead {#AppVer}
DefaultDirName={localappdata}\Programs\Fountainhead
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=FountainheadSetup-{#AppVer}
VersionInfoVersion={#AppVer}
SetupIconFile=logo.ico
UninstallDisplayIcon={app}\Fountainhead.exe
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start Fountainhead when I sign in to Windows"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "dist\Fountainhead.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Fountainhead"; Filename: "{app}\Fountainhead.exe"
Name: "{autodesktop}\Fountainhead"; Filename: "{app}\Fountainhead.exe"; Tasks: desktopicon
Name: "{userstartup}\Fountainhead"; Filename: "{app}\Fountainhead.exe"; Parameters: "--background"; Tasks: startup

[Run]
Filename: "{app}\Fountainhead.exe"; Description: "Launch Fountainhead"; Flags: nowait postinstall skipifsilent

[Code]
// Fountainhead lives in the tray with no window, so Windows' "close apps" request can't reach it.
// Stop it before copying files (it reopens after setup via the Launch checkbox).
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM Fountainhead.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  // 3.1.9: its app windows are Edge processes outside its process tree: left open, the updated app opened a second
  // one beside the dead first. Only Edge on a Fountainhead window profile (.fountainhead*\window) is closed.
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-CimInstance Win32_Process -Filter ''Name=\"msedge.exe\"'' | Where-Object { $_.CommandLine -like ''*--user-data-dir=*.fountainhead*\window*'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"',
    '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(1000);
  Result := '';
end;

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /T /IM Fountainhead.exe"; Flags: runhidden; RunOnceId: "StopApp"
; Your login, history and browser stay in %USERPROFILE%\.fountainhead; delete that folder to remove them too.
