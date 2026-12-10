; Inno-Setup-Skript für den Replay-Recorder.
; Wird von build.py aufgerufen (ISCC.exe /DAppVersion=x.y.z ReplayRecorder.iss).

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef Variant
  #define Variant "standard"
#endif
; Zwei Varianten mit gleicher AppId: eine ersetzt beim Installieren die andere
#if Variant == "plus"
  #define Edition " Plus"
  #define SetupBase "Replay-Recorder-Plus-Setup-"
#else
  #define Edition ""
  #define SetupBase "Replay-Recorder-Setup-"
#endif
#define AppName "Replay-Recorder"
#define AppExe "Replay-Recorder.exe"
#define RunKey "Software\Microsoft\Windows\CurrentVersion\Run"
#define ApprovedKey "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

[Setup]
AppId={{6F1C2B7E-4E0B-4C8E-9A51-3D2B8F0C7A14}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName}{#Edition} {#AppVersion}
; Installation nur für den aktuellen Benutzer -> keine Admin-Rechte nötig
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename={#SetupBase}{#AppVersion}
SetupIconFile=..\recorder.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}{#Edition}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Läuft der Recorder beim Update/Neuinstallieren, wird er vorher beendet
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "Desktop-Verknüpfung erstellen"; Flags: unchecked
Name: "autostart"; Description: "Automatisch mit Windows starten"
Name: "ffmpeg"; Description: "ffmpeg installieren (für die Aufnahme nötig, über winget; dabei werden die Lizenzbedingungen von winget und ffmpeg akzeptiert)"; Check: not FfmpegFound

[InstallDelete]
; Programmteile der vorherigen Version/Variante entfernen (z.B. Editor beim Wechsel auf Standard)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\{#Variant}\Replay-Recorder\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; Gleicher Eintrag wie "Mit Windows starten" im Tray-Menü
Root: HKCU; Subkey: "{#RunKey}"; ValueType: string; ValueName: "ReplayRecorder"; ValueData: """{app}\{#AppExe}"" --autostart"; Tasks: autostart

[Run]
Filename: "winget.exe"; Parameters: "install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements"; StatusMsg: "ffmpeg wird installiert ..."; Tasks: ffmpeg; Flags: waituntilterminated
Filename: "{app}\{#AppExe}"; Description: "{#AppName} jetzt starten"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Zwischenspeicher des Clip-Editors (Vorschaubilder, Browser-Profil); Clips bleiben erhalten
Type: filesandordirs; Name: "{userappdata}\{#AppName}\editor_cache"
Type: filesandordirs; Name: "{userappdata}\{#AppName}\editor_browser"

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/IM {#AppExe} /F"; Flags: runhidden; RunOnceId: "StopApp"

[Code]
function FfmpegFound: Boolean;
var
  R: TFindRec;
begin
  Result := FileSearch('ffmpeg.exe', GetEnv('PATH')) <> '';
  if not Result then
  begin
    Result := FindFirst(ExpandConstant('{localappdata}\Microsoft\WinGet\Packages\Gyan.FFmpeg*'), R);
    if Result then
      FindClose(R);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { Autostart abgewählt -> evtl. alten Eintrag entfernen }
  if (CurStep = ssPostInstall) and not WizardIsTaskSelected('autostart') then
    RegDeleteValue(HKCU, '{#RunKey}', 'ReplayRecorder');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { Autostart-Einträge entfernen (auch wenn sie im Tray-Menü gesetzt wurden) }
    RegDeleteValue(HKCU, '{#RunKey}', 'ReplayRecorder');
    RegDeleteValue(HKCU, '{#ApprovedKey}', 'ReplayRecorder');
  end;
end;
