; Installer di QOA (Inno Setup 6.1+, gratuito: https://jrsoftware.org/isdl.php)
; Compilazione:  python build_exe.py --installer      (oppure: ISCC installer\QOA.iss /DAppVersion=8.7.0)
; Installa per l'utente corrente in %LOCALAPPDATA%\QOA. I diritti di amministratore vengono chiesti solo per le scelte che li
; richiedono (driver ODBC, firewall, servizio). config.json e data\ stanno accanto a QOA.exe: aggiornamenti e disinstallazione non li
; toccano (alla disinstallazione si può scegliere di cancellarli).
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define OdbcUrl "https://go.microsoft.com/fwlink/?linkid=2378279"

[Setup]
AppId={{6F1D6C7A-2B7E-4C58-9E57-51A0F2B0C0A1}
AppName=QOA - Query Optimizer & Analyzer
AppVersion={#AppVersion}
AppVerName=QOA {#AppVersion}
AppPublisher=Amilon
DefaultDirName={localappdata}\QOA
DefaultGroupName=QOA
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousAppDir=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=QOA-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\QOA.exe
UninstallDisplayName=QOA - Query Optimizer & Analyzer
CloseApplications=force
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64compatible
SetupLogging=yes

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon"; Description: "Crea un collegamento sul desktop"; GroupDescription: "Collegamenti:"
Name: "startup"; Description: "Avvia QOA all'accesso a Windows (icona vicino all'orologio)"; GroupDescription: "Avvio:"; Flags: exclusive
Name: "service"; Description: "Servizio: parte all'accensione del PC anche senza login (chiede diritti di amministratore e la password di Windows)"; GroupDescription: "Avvio:"; Flags: exclusive unchecked
Name: "manual"; Description: "Solo a mano, dal menu Start"; GroupDescription: "Avvio:"; Flags: exclusive unchecked
Name: "odbc"; Description: "Installa il driver Microsoft ODBC 18 per SQL Server (manca su questo PC; chiede diritti di amministratore)"; GroupDescription: "Requisiti:"; Check: OdbcMissing

[Files]
Source: "..\QOA.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\servers.example.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.json"; DestDir: "{app}"; DestName: "config.json"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\QOA"; Filename: "{app}\QOA.exe"
Name: "{group}\QOA - impostazioni (console)"; Filename: "{app}\QOA.exe"; Parameters: "settings"
Name: "{group}\QOA - diagnosi (console)"; Filename: "{app}\QOA.exe"; Parameters: "doctor"
Name: "{group}\Disinstalla QOA"; Filename: "{uninstallexe}"
Name: "{userdesktop}\QOA"; Filename: "{app}\QOA.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "QOA"; ValueData: """{app}\QOA.exe"""; Tasks: startup; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "QOA"; ValueType: none; Tasks: service manual; Flags: deletevalue

[Run]
Filename: "{app}\QOA.exe"; Description: "Avvia QOA ora"; Flags: nowait postinstall skipifsilent; Check: not WizardIsTaskSelected('service')
; aggiornamento automatico (Setup silenzioso lanciato da QOA): QOA riparte da solo, oppure riparte il servizio
Filename: "{app}\QOA.exe"; Parameters: "--no-browser"; Flags: nowait skipifnotsilent runasoriginaluser; Check: not ServiceInstalled
Filename: "{sys}\schtasks.exe"; Parameters: "/run /tn QueryOptimizerMonitor"; Flags: runhidden skipifnotsilent; Check: ServiceInstalled

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM QOA.exe"; Flags: runhidden; RunOnceId: "StopQOA"
Filename: "{sys}\schtasks.exe"; Parameters: "/end /tn QueryOptimizerMonitor"; Flags: runhidden; RunOnceId: "EndTask"

[Code]
var
  SqlPage, AccessPage, PbiPage: TInputQueryWizardPage;
  PhonePage: TInputOptionWizardPage;
  FirstInstall: Boolean;

function OdbcMissing: Boolean;
begin
  Result := not (RegKeyExists(HKLM64, 'SOFTWARE\ODBC\ODBCINST.INI\ODBC Driver 18 for SQL Server') or
                 RegKeyExists(HKLM64, 'SOFTWARE\ODBC\ODBCINST.INI\ODBC Driver 17 for SQL Server') or
                 RegKeyExists(HKLM32, 'SOFTWARE\ODBC\ODBCINST.INI\ODBC Driver 18 for SQL Server') or
                 RegKeyExists(HKLM32, 'SOFTWARE\ODBC\ODBCINST.INI\ODBC Driver 17 for SQL Server'));
end;

function ServiceInstalled: Boolean;
var Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\schtasks.exe'), '/query /tn QueryOptimizerMonitor', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function NoConfigYet: Boolean;
begin
  Result := not FileExists(AddBackslash(WizardDirValue) + 'config.json');
end;

function JsonEsc(S: String): String;
begin
  StringChangeEx(S, '\', '\\', True);
  StringChangeEx(S, '"', '\"', True);
  Result := S;
end;

procedure InitializeWizard;
begin
  SqlPage := CreateInputQueryPage(wpSelectTasks, 'SQL Server da monitorare',
    'Indica il server e la porta della dashboard.', 'QOA usa il tuo utente Windows per collegarsi a SQL Server.');
  SqlPage.Add('Server SQL (nome o indirizzo):', False);
  SqlPage.Add('Porta della dashboard:', False);
  SqlPage.Values[0] := 'AMLSQLBI';
  SqlPage.Values[1] := '8765';

  AccessPage := CreateInputQueryPage(SqlPage.ID, 'Password della dashboard',
    'Protegge la dashboard e serve per usarla dal telefono o da altri PC.',
    'Almeno 8 caratteri. Lasciala vuota per usare QOA solo da questo PC (la puoi impostare dopo).');
  AccessPage.Add('Password:', True);
  AccessPage.Add('Ripeti la password:', True);

  PhonePage := CreateInputOptionPage(AccessPage.ID, 'Telefono e altri PC',
    'Vuoi aprire QOA anche dal telefono (app QOA) o da altri PC della rete?',
    'Se scegli sì, QOA crea un certificato HTTPS e apre le porte nel firewall di Windows (chiede diritti di amministratore). Serve la password.',
    False, False);
  PhonePage.Add('Sì, rendi QOA raggiungibile dalla rete (telefono, altri PC)');

  PbiPage := CreateInputQueryPage(PhonePage.ID, 'Power BI (facoltativo)',
    'Dati dell''app registrata in Microsoft Entra ID.',
    'Lascia vuoto se non usi la sezione Power BI: li puoi inserire dopo nelle Impostazioni.');
  PbiPage.Add('Tenant ID (ID directory):', False);
  PbiPage.Add('Client ID (ID applicazione):', False);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := ((PageID = SqlPage.ID) or (PageID = AccessPage.ID) or (PageID = PhonePage.ID) or (PageID = PbiPage.ID)) and not NoConfigYet;
end;

function CanWrite(Dir: String): Boolean;
var T: String;
begin
  T := AddBackslash(Dir) + 'qoa-write-test.tmp';
  Result := ForceDirectories(Dir) and SaveStringToFile(T, 'x', False);
  if Result then DeleteFile(T);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    { QOA tiene config.json e data\ accanto a QOA.exe: la cartella deve essere scrivibile dal tuo utente }
    if not CanWrite(WizardDirValue) then begin
      MsgBox('Non posso scrivere in questa cartella con il tuo utente (per esempio "Programmi" richiede l''amministratore).' + #13#10 +
             'QOA salva impostazioni e dati accanto al programma: scegli una cartella tua, per esempio ' + ExpandConstant('{localappdata}\QOA') + ' oppure C:\QOA.', mbError, MB_OK);
      Result := False;
    end;
  end else if CurPageID = SqlPage.ID then begin
    if (Trim(SqlPage.Values[0]) = '') or (StrToIntDef(SqlPage.Values[1], 0) < 1) or (StrToIntDef(SqlPage.Values[1], 0) > 65535) then begin
      MsgBox('Indica il nome del server e una porta valida (1-65535).', mbError, MB_OK);
      Result := False;
    end;
  end else if CurPageID = AccessPage.ID then begin
    if AccessPage.Values[0] <> AccessPage.Values[1] then begin
      MsgBox('Le due password non coincidono.', mbError, MB_OK);
      Result := False;
    end else if (AccessPage.Values[0] <> '') and (Length(AccessPage.Values[0]) < 8) then begin
      MsgBox('La password deve avere almeno 8 caratteri.', mbError, MB_OK);
      Result := False;
    end;
  end else if CurPageID = PhonePage.ID then begin
    if PhonePage.Values[0] and (AccessPage.Values[0] = '') then begin
      MsgBox('Per usare QOA dalla rete serve una password: torna indietro e impostala.', mbError, MB_OK);
      Result := False;
    end;
  end else if CurPageID = wpReady then
    FirstInstall := NoConfigYet;     { prima che [Files] copi il config.json di partenza }
end;

procedure RunElevated(const Exe, Params: String; Show: Integer);
var Code: Integer;
begin
  if not ShellExec('runas', Exe, Params, '', Show, ewWaitUntilTerminated, Code) then
    Log('Comando con diritti di amministratore non eseguito: ' + Exe + ' ' + Params);
end;

procedure InstallOdbc;
var Msi: String;
begin
  WizardForm.StatusLabel.Caption := 'Scarico il driver ODBC 18 da Microsoft...';
  try
    DownloadTemporaryFile('{#OdbcUrl}', 'msodbcsql18.msi', '', nil);
    Msi := ExpandConstant('{tmp}\msodbcsql18.msi');
    WizardForm.StatusLabel.Caption := 'Installo il driver ODBC 18...';
    RunElevated(ExpandConstant('{sys}\msiexec.exe'), '/i "' + Msi + '" /qb IACCEPTMSODBCSQLLICENSETERMS=YES', SW_SHOW);
  except
    MsgBox('Non sono riuscito a scaricare il driver ODBC. Installalo a mano da Microsoft ("ODBC Driver 18 for SQL Server").', mbInformation, MB_OK);
  end;
end;

procedure ApplyChoices;
var F, J: String; Code, Port: Integer;
begin
  Port := StrToIntDef(SqlPage.Values[1], 8765);
  F := ExpandConstant('{tmp}\qoa-setup.json');
  J := '{"server": "' + JsonEsc(Trim(SqlPage.Values[0])) + '", "port": ' + IntToStr(Port) +
       ', "password": "' + JsonEsc(AccessPage.Values[0]) + '", "phone": ';
  if PhonePage.Values[0] then J := J + 'true' else J := J + 'false';
  J := J + ', "pbi_tenant_id": "' + JsonEsc(Trim(PbiPage.Values[0])) + '", "pbi_client_id": "' + JsonEsc(Trim(PbiPage.Values[1])) + '"}';
  SaveStringToFile(F, J, False);
  WizardForm.StatusLabel.Caption := 'Applico le impostazioni...';
  Exec(ExpandConstant('{app}\QOA.exe'), 'configure "' + F + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
  DeleteFile(F);
  if PhonePage.Values[0] then begin
    WizardForm.StatusLabel.Caption := 'Apro le porte nel firewall di Windows...';
    RunElevated(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall add rule name="QOA dashboard" dir=in action=allow protocol=TCP localport=' +
      IntToStr(Port) + ',' + IntToStr(Port + 10), SW_HIDE);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin
    if WizardIsTaskSelected('odbc') then InstallOdbc;
    if FirstInstall and not WizardSilent then ApplyChoices;
    if WizardIsTaskSelected('service') and not WizardSilent then begin
      WizardForm.StatusLabel.Caption := 'Installo il servizio (ti chiede la password di Windows)...';
      RunElevated(ExpandConstant('{app}\QOA.exe'), 'service install', SW_SHOW);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var App: String; Code: Integer;
begin
  App := ExpandConstant('{app}');
  if CurUninstallStep = usUninstall then begin
    if ServiceInstalled then
      if MsgBox('QOA è installato anche come servizio di Windows. Lo rimuovo? (chiede diritti di amministratore)', mbConfirmation, MB_YESNO) = IDYES then
        ShellExec('runas', ExpandConstant('{sys}\schtasks.exe'), '/delete /tn QueryOptimizerMonitor /f', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end;
  if CurUninstallStep = usPostUninstall then begin
    if MsgBox('Vuoi cancellare anche le impostazioni (config.json) e i dati raccolti (cartella data)?' + #13#10 +
              'Scegli No se pensi di reinstallare QOA.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then begin
      DelTree(App + '\data', True, True, True);
      DeleteFile(App + '\config.json');
      DeleteFile(App + '\config.json.bak');
      DeleteFile(App + '\servers.json');
      RemoveDir(App);
    end else
      MsgBox('Impostazioni e dati sono rimasti in:' + #13#10 + App, mbInformation, MB_OK);
  end;
end;
