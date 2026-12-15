; Installer di QOA (Inno Setup 6, gratuito: https://jrsoftware.org/isdl.php)
; Compilazione:  python build_exe.py --installer      (oppure: ISCC installer\QOA.iss /DAppVersion=8.5.7)
; Installa per l'utente corrente in %LOCALAPPDATA%\QOA, senza diritti di amministratore.
; config.json e data\ stanno accanto a QOA.exe e NON vengono mai toccati da aggiornamento o disinstallazione.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F1D6C7A-2B7E-4C58-9E57-51A0F2B0C0A1}
AppName=QOA - Query Optimizer & Analyzer
AppVersion={#AppVersion}
AppPublisher=Amilon
DefaultDirName={localappdata}\QOA
DefaultGroupName=QOA
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=QOA-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\QOA.exe
CloseApplications=force
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon"; Description: "Crea un collegamento sul desktop"; GroupDescription: "Collegamenti:"
Name: "startup"; Description: "Avvia QOA all'accesso a Windows (icona vicino all'orologio)"; GroupDescription: "Avvio:"

[Files]
Source: "..\QOA.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; DestName: "config.json"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\QOA"; Filename: "{app}\QOA.exe"
Name: "{group}\QOA - impostazioni (console)"; Filename: "{app}\QOA.exe"; Parameters: "settings"
Name: "{group}\Disinstalla QOA"; Filename: "{uninstallexe}"
Name: "{userdesktop}\QOA"; Filename: "{app}\QOA.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "QOA"; ValueData: """{app}\QOA.exe"""; Tasks: startup; Flags: uninsdeletevalue

[Run]
Filename: "{app}\QOA.exe"; Description: "Avvia QOA ora"; Flags: nowait postinstall skipifsilent
Filename: "{app}\QOA.exe"; Flags: nowait skipifnotsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM QOA.exe"; Flags: runhidden; RunOnceId: "StopQOA"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    MsgBox('QOA è stato rimosso. Le tue impostazioni (config.json) e i dati (cartella data) sono rimasti in:' + #13#10 + ExpandConstant('{app}') + #13#10 + 'Cancellali a mano se non ti servono più.', mbInformation, MB_OK);
end;
