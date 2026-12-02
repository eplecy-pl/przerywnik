#ifndef MyAppVersion
  #error MyAppVersion must be provided by scripts/build_release.py
#endif
#ifndef MyNumericVersion
  #error MyNumericVersion must be provided by scripts/build_release.py
#endif
#ifndef SourceExe
  #error SourceExe must be provided by scripts/build_release.py
#endif
#ifndef OutputDir
  #error OutputDir must be provided by scripts/build_release.py
#endif
#ifndef SetupIcon
  #error SetupIcon must be provided by scripts/build_release.py
#endif
#ifndef ProjectUrl
  #define ProjectUrl "https://eplecy.pl/przerywnik/"
#endif

[Setup]
AppId={{4FE473A6-9F5C-4B85-9F0E-B2CF79B593E9}
AppName=Przerywnik
AppVersion={#MyAppVersion}
AppVerName=Przerywnik {#MyAppVersion}
AppPublisher=eplecy.pl
AppPublisherURL={#ProjectUrl}
AppSupportURL={#ProjectUrl}
AppUpdatesURL={#ProjectUrl}
VersionInfoVersion={#MyNumericVersion}
VersionInfoCompany=eplecy.pl
VersionInfoDescription=Instalator Przerywnika
VersionInfoProductName=Przerywnik
VersionInfoCopyright=eplecy.pl
DefaultDirName={code:DefaultInstallDir}
DefaultGroupName=Przerywnik
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
SetupIconFile={#SetupIcon}
UninstallDisplayIcon={app}\Przerywnik.exe
InfoBeforeFile=..\TERMS.txt
OutputDir={#OutputDir}
OutputBaseFilename=Przerywnik-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern dynamic
DisableWelcomePage=no
DisableDirPage=no
DisableProgramGroupPage=yes
AllowNoIcons=yes
CloseApplications=no
CloseApplicationsFilter=Przerywnik.exe
RestartApplications=no
SetupLogging=yes
UsePreviousAppDir=no
UsePreviousTasks=yes
UsePreviousGroup=yes
Uninstallable=not IsPortableUpdate
CreateUninstallRegKey=not IsPortableUpdate
#ifdef AuthenticodeSignTool
SignTool={#AuthenticodeSignTool}
SignedUninstaller=yes
#endif

[Languages]
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"

[Messages]
WindowsVersionNotSupported=Ta wersja Przerywnika wymaga Windows 10 lub 11 z obsługą aplikacji x64. Windows 10 w wersji 32-bitowej nie jest obsługiwany.%n%nSprawdź typ systemu w Ustawienia > System > Informacje. Jeśli masz Windows x64, przekaż pomocy eplecy ten komunikat i nazwę pobranego pliku.

[Tasks]
Name: "desktopicon"; Description: "Utwórz skrót na pulpicie"; GroupDescription: "Dodatkowe skróty:"; Flags: unchecked

[Files]
#ifdef MaintenanceFilesInclude
#include MaintenanceFilesInclude
#else
; ExtractTemporaryFile runs before installation. Use the same Source path as
; the installed image so Inno stores it once, ahead of the solid data stream.
Source: "{#SourceExe}"; DestName: "Przerywnik-maintenance.exe"; Flags: dontcopy
#endif
#ifdef BundleFilesInclude
#include BundleFilesInclude
#else
#ifdef AuthenticodeSignTool
Source: "{#SourceExe}"; DestDir: "{app}"; DestName: "Przerywnik.exe"; Flags: ignoreversion signcheck
#else
Source: "{#SourceExe}"; DestDir: "{app}"; DestName: "Przerywnik.exe"; Flags: ignoreversion
#endif
Source: "..\LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\TERMS.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
#endif
[Icons]
Name: "{userprograms}\Przerywnik"; Filename: "{app}\Przerywnik.exe"; WorkingDir: "{app}"; Check: not IsPortableUpdate
Name: "{userdesktop}\Przerywnik"; Filename: "{app}\Przerywnik.exe"; WorkingDir: "{app}"; Tasks: desktopicon; Check: not IsPortableUpdate

[Run]
Filename: "{app}\Przerywnik.exe"; Description: "Uruchom Przerywnik"; Flags: nowait postinstall skipifsilent; Check: not IsPrivateUpdate

[Code]
var
  DefaultDirButton: TNewButton;
  AutorunPage: TInputOptionWizardPage;
  TelemetryPage: TInputOptionWizardPage;
  TelemetryHasKeep: Boolean;
  ResetPage: TInputOptionWizardPage;
  ResetProbe: Integer;
  ProbeFailed: Boolean;
  PendingUpdateRecovery: Boolean;
  PendingUpdateRecoveryInProgress: Boolean;
  ProbeDetail: String;
  IsExistingInstall: Boolean;
  FreshProfileCandidate: Boolean;
  ResetConfigIndex: Integer;
  ResetHistoryIndex: Integer;
  ResetOptionCount: Integer;
  HasResetConfig: Boolean;
  HasResetHistory: Boolean;
  UpdateLockHandle: THandle;
  AppLockGuardHandle: THandle;
  InstallOperationId: String;

procedure ExtractMaintenanceRuntime();
begin
#ifdef MaintenanceFilesInclude
  ExtractTemporaryFiles('{tmp}\Przerywnik-maintenance\*');
#else
  ExtractTemporaryFile('Przerywnik-maintenance.exe');
#endif
end;

function MaintenanceExecutable(): String;
begin
#ifdef MaintenanceFilesInclude
  Result := ExpandConstant('{tmp}\Przerywnik-maintenance\Przerywnik.exe');
#else
  Result := ExpandConstant('{tmp}\Przerywnik-maintenance.exe');
#endif
end;

function IsPrivateUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:PRZERYWNIKUPDATE|}') <> '';
end;

function IsPortableUpdate(): Boolean;
var
  Target: String;
begin
  Target := ExpandConstant('{param:DIR|}');
  Result := IsPrivateUpdate() and (Target <> '') and
    (FileExists(AddBackslash(Target) + 'portable.flag') or
     DirExists(AddBackslash(Target) + 'data'));
end;

function CanonicalInstallDir(): String;
begin
  Result := ExpandConstant('{localappdata}\Programs\Przerywnik');
end;

function DefaultInstallDir(Param: String): String;
var
  PreviousDir: String;
begin
  Result := CanonicalInstallDir();
  if not IsPrivateUpdate() then
    if RegQueryStringValue(HKEY_CURRENT_USER,
      'Software\Microsoft\Windows\CurrentVersion\Uninstall\{4FE473A6-9F5C-4B85-9F0E-B2CF79B593E9}_is1',
      'InstallLocation', PreviousDir) then
      if PreviousDir <> '' then Result := PreviousDir;
end;

procedure RestoreDefaultDirClick(Sender: TObject);
begin
  if IsPrivateUpdate() or WizardSilent() then exit;
  WizardForm.DirEdit.Text := CanonicalInstallDir();
  WizardForm.ActiveControl := WizardForm.DirEdit;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { Normal reinstalls expose the directory choice; private updates keep /DIR. }
  Result := (PageID = wpSelectDir) and IsPrivateUpdate();
end;

function AuthorizePrivateSetup(Caller: String): Boolean;
var
  Code: Integer;
  Params: String;
  Launched: Boolean;
begin
  Result := False;
  Code := -1;
  Launched := False;
  try
    if not FileExists(MaintenanceExecutable()) then
      ExtractMaintenanceRuntime();
    Params := '--update-setup-authorize ' + ExpandConstant('{param:PRZERYWNIKUPDATE|}') +
      ' "' + ExpandConstant('{app}') + '" "' + ExpandConstant('{srcexe}') + '"';
    Launched := Exec(MaintenanceExecutable(), Params,
      ExtractFileDir(MaintenanceExecutable()), SW_HIDE, ewWaitUntilTerminated, Code);
    if Launched then
      Result := ((Code = 0) and not IsPortableUpdate()) or
        ((Code = 2) and IsPortableUpdate());
    if not Result then
      if Launched then
        Log('Private update authorization failed: caller=' + Caller + '; helper_exit=' + IntToStr(Code))
      else
        Log('Private update authorization failed: caller=' + Caller + '; launch_error=' + IntToStr(Code));
  except
    Log('Private update authorization failed: caller=' + Caller + '; stage=exception');
    Result := False;
  end;
end;

function CreateFileW(FileName: String; DesiredAccess, ShareMode: LongWord;
  SecurityAttributes: THandle; CreationDisposition, FlagsAndAttributes: LongWord;
  TemplateFile: THandle): THandle;
external 'CreateFileW@kernel32.dll stdcall';

function CloseHandle(Handle: THandle): Boolean;
external 'CloseHandle@kernel32.dll stdcall';

function GetTickCount(): LongWord;
external 'GetTickCount@kernel32.dll stdcall';

function GetCurrentProcessId(): LongWord;
external 'GetCurrentProcessId@kernel32.dll stdcall';

function MoveFileExW(ExistingName, NewName: String; Flags: LongWord): Boolean;
external 'MoveFileExW@kernel32.dll stdcall';

function NewOperationId(): String;
var
  Value: String;
begin
  Value := GetDateTimeString('yyyymmddhhnnsszzz', '-', '-') + '|' +
    IntToStr(GetTickCount()) + '|' + IntToStr(GetCurrentProcessId()) + '|' +
    ExpandConstant('{tmp}') + '|' + ExpandConstant('{app}');
  Result := Copy(LowerCase(GetSHA256OfString(Value)), 1, 32);
end;

function AcquireUpdateLock(): Boolean;
var
  UpdatesDir: String;
  LockPath: String;
begin
  Result := False;
  UpdatesDir := ExpandConstant('{localappdata}\eplecy\Przerywnik\updates');
  if not ForceDirectories(UpdatesDir) then
    exit;
  LockPath := AddBackslash(UpdatesDir) + 'update.lock';
  UpdateLockHandle := CreateFileW(LockPath, $C0000000, 0, 0, 4, 128, 0);
  Result := NativeInt(UpdateLockHandle) <> -1;
end;

function AcquireAppLockGuard(): Boolean;
var
  ProfileDir: String;
  LockPath: String;
begin
  Result := False;
  ProfileDir := ExpandConstant('{localappdata}\eplecy\Przerywnik');
  if not ForceDirectories(ProfileDir) then
    exit;
  LockPath := AddBackslash(ProfileDir) + 'app.lock';
  AppLockGuardHandle := CreateFileW(LockPath, $C0000000, 0, 0, 4, 128, 0);
  Result := NativeInt(AppLockGuardHandle) <> -1;
end;

procedure ReleaseAppLockGuard();
begin
  if NativeInt(AppLockGuardHandle) <> -1 then
  begin
    CloseHandle(AppLockGuardHandle);
    AppLockGuardHandle := THandle(-1);
  end;
end;

procedure ReleaseUpdateLock();
begin
  if NativeInt(UpdateLockHandle) <> -1 then
  begin
    CloseHandle(UpdateLockHandle);
    UpdateLockHandle := THandle(-1);
  end;
end;

function ProbeExistingProfile(): Boolean;
var
  ResultCode: Integer;
  Attempt: Integer;
  ProbePath: String;
  PromptResult: Integer;
begin
  Result := False;
  try
    ExtractMaintenanceRuntime();
  except
    ProbeFailed := True;
    ProbeDetail := 'Nie udało się przygotować bezpiecznego odczytu wcześniejszych danych.';
    exit;
  end;
  ProbePath := MaintenanceExecutable();
  if not Exec(ProbePath, '--maintenance probe', ExtractFileDir(ProbePath), SW_HIDE,
      ewWaitUntilTerminated, ResultCode) then
  begin
    ProbeFailed := True;
    ProbeDetail := 'Nie udało się uruchomić lokalnej kontroli profilu Przerywnika. Zamknij Setup i ponów próbę. Nie zmieniliśmy danych.';
    Log('Profile probe helper launch failed (' + IntToStr(ResultCode) + '): ' + SysErrorMessage(ResultCode));
    exit;
  end;
  if ResultCode = 4 then
  begin
    PromptResult := MsgBox('Zamknij Przerywnika przez ikonę obok zegara, a następnie kliknij OK.', mbInformation, MB_OKCANCEL);
    if PromptResult = IDOK then
      for Attempt := 1 to 12 do
      begin
        Sleep(500);
        if not Exec(ProbePath, '--maintenance probe', ExtractFileDir(ProbePath), SW_HIDE,
            ewWaitUntilTerminated, ResultCode) then
        begin
          ProbeDetail := 'Nie udało się ponowić lokalnej kontroli profilu. Zamknij Setup i ponów próbę. Nie zmieniliśmy danych.';
          ProbeFailed := True;
          Log('Profile probe retry launch failed (' + IntToStr(ResultCode) + '): ' + SysErrorMessage(ResultCode));
          exit;
        end;
        if ResultCode <> 4 then break;
      end;
  end
  else if ResultCode = 5 then
  begin
    for Attempt := 1 to 10 do
    begin
      Sleep(500);
      if not Exec(ProbePath, '--maintenance probe', ExtractFileDir(ProbePath), SW_HIDE,
          ewWaitUntilTerminated, ResultCode) then
      begin
        ProbeDetail := 'Nie udało się ponowić kontroli aktualizacji. Zamknij Setup i ponów próbę. Nie zmieniliśmy danych.';
        ProbeFailed := True;
        Log('Update probe retry launch failed (' + IntToStr(ResultCode) + '): ' + SysErrorMessage(ResultCode));
        exit;
      end;
      if ResultCode <> 5 then break;
    end;
  end;
  if (ResultCode = 5) and PendingUpdateRecoveryInProgress then
    PendingUpdateRecovery := True;
  if ResultCode = 6 then
  begin
    PendingUpdateRecovery := True;
    IsExistingInstall := True;
    ResetProbe := 0;
    Log('Pending update recovery deferred until the user confirms Setup.');
    Result := True;
    exit;
  end;
  if (ResultCode < 0) or (ResultCode > 3) then
  begin
    ProbeFailed := True;
    if ResultCode = 4 then
      ProbeDetail := 'Przerywnik nadal korzysta z profilu. Zamknij aplikację i ponów Setup. Nie zmieniliśmy danych.'
    else if ResultCode = 5 then
      ProbeDetail := 'Aktualizacja lub inny Setup nadal działa. Poczekaj na jego zakończenie i ponów próbę. Nie zmieniliśmy danych.'
    else if ResultCode = 6 then
      ProbeDetail := 'Poprzednia aktualizacja nie została dokończona. Setup wstrzymał instalację; ustawienia i historia pozostały bez zmian. Zachowaj dziennik Setup i skontaktuj się z pomocą eplecy.pl.'
    else if ResultCode = 7 then
      ProbeDetail := 'Zapis odzyskiwania lub aktualizacji jest nieprawidłowy. Setup nie zmienił danych; zachowaj dziennik instalatora i skontaktuj się z pomocą eplecy.pl.'
    else if ResultCode = 8 then
      ProbeDetail := 'Nie można bezpiecznie odczytać istniejących ustawień. Setup nie zmienił danych; zachowaj dziennik i skontaktuj się z pomocą eplecy.pl.'
    else if ResultCode = 14 then
      ProbeDetail := 'System nie pozwolił bezpiecznie odczytać profilu lub plików kontroli. Sprawdź dostęp do danych i ponów próbę. Nie zmieniliśmy danych.'
    else
      ProbeDetail := 'Kontrola profilu Przerywnika zakończyła się nieobsługiwanym kodem ' + IntToStr(ResultCode) + '. Nie zmieniliśmy danych.';
    Log('Profile probe failed with maintenance exit code ' + IntToStr(ResultCode) + '.');
    exit;
  end;
  ResetProbe := ResultCode;
  Result := True;
end;

function IsInstalledVersionPresent(): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(HKEY_CURRENT_USER,
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{4FE473A6-9F5C-4B85-9F0E-B2CF79B593E9}_is1',
    'DisplayVersion', Version);
end;

procedure InitializeWizard();
begin
  FreshProfileCandidate :=
    not DirExists(ExpandConstant('{localappdata}\eplecy\Przerywnik')) and
    not DirExists(ExpandConstant('{localappdata}\eplecy\WymuszaczPrzerw'));
  IsExistingInstall := IsInstalledVersionPresent();
  ProbeFailed := False;
  PendingUpdateRecovery := False;
  PendingUpdateRecoveryInProgress := False;
  ProbeDetail := '';
  ResetProbe := 0;
  UpdateLockHandle := THandle(-1);
  AppLockGuardHandle := THandle(-1);
  HasResetConfig := False;
  HasResetHistory := False;
  ResetConfigIndex := -1;
  ResetHistoryIndex := -1;
  ResetOptionCount := 0;
  if IsPrivateUpdate() then
  begin
    ProbeFailed := not AuthorizePrivateSetup('wizard-init');
    ProbeDetail := 'Nie można potwierdzić właściciela i plików aktualizacji. Niczego nie zmieniliśmy.';
    exit;
  end;
  if not WizardSilent() then
  begin
    DefaultDirButton := TNewButton.Create(WizardForm);
    DefaultDirButton.Parent := WizardForm.SelectDirPage;
    DefaultDirButton.Caption := 'Użyj domyślnego folderu';
    DefaultDirButton.Left := WizardForm.DirEdit.Left;
    DefaultDirButton.Top := WizardForm.DirBrowseButton.Top +
      WizardForm.DirBrowseButton.Height + ScaleY(8);
    DefaultDirButton.Width := WizardForm.CalculateButtonWidth([DefaultDirButton.Caption]);
    DefaultDirButton.Height := WizardForm.DirBrowseButton.Height;
    DefaultDirButton.Anchors := [akLeft, akTop];
    DefaultDirButton.OnClick := @RestoreDefaultDirClick;
  end;
  ProbeExistingProfile();
  IsExistingInstall := IsExistingInstall or (ResetProbe <> 0);

  AutorunPage := CreateInputOptionPage(wpSelectDir,
    'Uruchamianie Przerywnika',
    'Wybierz zachowanie autostartu',
    'Ustawienie można później zmienić w aplikacji.',
    True, False);
  if IsExistingInstall then
  begin
    AutorunPage.Add('Zachowaj obecne ustawienie');
    AutorunPage.Add('Uruchamiaj Przerywnik po zalogowaniu do Windows');
    AutorunPage.Add('Nie uruchamiaj Przerywnika automatycznie');
    AutorunPage.Values[0] := True;
  end
  else
  begin
    AutorunPage.Add('Uruchamiaj Przerywnik po zalogowaniu do Windows');
    AutorunPage.Add('Nie uruchamiaj Przerywnika automatycznie');
    AutorunPage.Values[0] := True;
  end;

  TelemetryPage := CreateInputOptionPage(AutorunPage.ID,
    'Dane diagnostyczne',
    'Wybierz ustawienie danych diagnostycznych',
    'Lekkie podsumowania pomagają rozwijać aplikację. Zakres danych i politykę prywatności opisaliśmy we wcześniejszym ekranie. Ustawienie zmienisz również w aplikacji.',
    True, False);
  TelemetryHasKeep := not FreshProfileCandidate;
  if TelemetryHasKeep then
    TelemetryPage.Add('Zachowaj obecne ustawienie');
  TelemetryPage.Add('Wysyłaj lekkie dane diagnostyczne');
  TelemetryPage.Add('Nie wysyłaj danych diagnostycznych');
  TelemetryPage.Values[0] := True;

  if (ResetProbe <> 0) and not ProbeFailed then
  begin
    ResetPage := CreateInputOptionPage(TelemetryPage.ID,
      'Wcześniejsze dane Przerywnika',
      'Znaleziono wcześniejsze ustawienia lub dane Przerywnika. Domyślnie je zachowamy.',
      'Zaznacz tylko wybrane elementy. Zachowamy karty, obrazy, dzienniki i kopie odzyskania. Przywrócenie ustawień wyłącza diagnostykę, chyba że wybrano jej włączenie na poprzednim ekranie. To nie usuwa podsumowań wcześniej wysłanych do eplecy.pl; tę osobną opcję znajdziesz w Prywatności aplikacji.',
      False, False);
    if (ResetProbe = 1) or (ResetProbe = 3) then
    begin
      ResetConfigIndex := ResetOptionCount;
      ResetPage.Add('Przywróć domyślne ustawienia');
      HasResetConfig := True;
      ResetPage.Values[ResetConfigIndex] := False;
      Inc(ResetOptionCount);
    end;
    if (ResetProbe = 2) or (ResetProbe = 3) then
    begin
      ResetHistoryIndex := ResetOptionCount;
      ResetPage.Add('Wyczyść historię przerw i punkty na tym komputerze');
      HasResetHistory := True;
      ResetPage.Values[ResetHistoryIndex] := False;
      Inc(ResetOptionCount);
    end;
  end;
end;

function ResetChoice(): String;
var
  ResetConfig: Boolean;
  ResetHistory: Boolean;
begin
  ResetConfig := False;
  ResetHistory := False;
  if HasResetConfig then
    ResetConfig := ResetPage.Values[ResetConfigIndex];
  if HasResetHistory then
    ResetHistory := ResetPage.Values[ResetHistoryIndex];
  if ResetConfig and ResetHistory then
    Result := 'both'
  else if ResetConfig then
    Result := 'config'
  else if ResetHistory then
    Result := 'history'
  else
    Result := 'none';
end;

function AutorunChoice(): String;
begin
  if WizardSilent then
  begin
    Result := 'keep';
    exit;
  end;
  if IsExistingInstall then
  begin
    if AutorunPage.Values[0] then
      Result := 'keep'
    else if AutorunPage.Values[1] then
      Result := 'on'
    else
      Result := 'off';
  end
  else if AutorunPage.Values[0] then
    Result := 'on'
  else
    Result := 'off';
end;

function TelemetryChoice(): String;
begin
  if WizardSilent then
    Result := 'keep'
  else if TelemetryHasKeep then
  begin
    if TelemetryPage.Values[0] then Result := 'keep'
    else if TelemetryPage.Values[1] then Result := 'on'
    else Result := 'off';
  end
  else if TelemetryPage.Values[0] then Result := 'on'
  else Result := 'off';
end;

function FriendlyChoice(Value: String): String;
begin
  if Value = 'on' then Result := 'włącz'
  else if Value = 'off' then Result := 'wyłącz'
  else if Value = 'keep' then Result := 'zachowaj obecne ustawienie'
  else if Value = 'config' then Result := 'przywróć domyślne ustawienia; zachowaj historię'
  else if Value = 'history' then Result := 'wyczyść historię i punkty; zachowaj ustawienia'
  else if Value = 'both' then Result := 'przywróć ustawienia oraz wyczyść historię i punkty'
  else Result := 'zachowaj ustawienia i historię';
end;

function InstallMarkerPath(): String;
begin
  Result := ExpandConstant('{localappdata}\eplecy\Przerywnik\updates\setup-pending.ini');
end;

function BeginInstallMarker(): Boolean;
var
  Pending, Temporary, ExistingTarget: String;
begin
  Result := False;
  Pending := InstallMarkerPath();
  if FileExists(Pending) then
  begin
    ExistingTarget := GetIniString('Install', 'Target', '', Pending);
    if (ExistingTarget = '') or
      (CompareText(ExpandFileName(ExistingTarget), ExpandFileName(ExpandConstant('{app}'))) <> 0) then exit;
    if GetIniString('Install', 'Version', '', Pending) = '{#MyAppVersion}' then
      FreshProfileCandidate := GetIniString('Install', 'NewProfile', '0', Pending) = '1';
    if (GetIniString('Install', 'Version', '', Pending) = '{#MyAppVersion}') and
       (GetIniString('Install', 'Reset', '', Pending) = ResetChoice()) and
       (GetIniString('Install', 'Autostart', '', Pending) = AutorunChoice()) and
       (GetIniString('Install', 'Telemetry', '', Pending) = TelemetryChoice()) then
      InstallOperationId := GetIniString('Install', 'OperationId', '', Pending);
  end;
  if Length(InstallOperationId) <> 32 then InstallOperationId := NewOperationId();
  Temporary := Pending + '.' + NewOperationId() + '.tmp';
  if not SetIniString('Install', 'Target', ExpandConstant('{app}'), Temporary) then exit;
  if not SetIniString('Install', 'Version', '{#MyAppVersion}', Temporary) then exit;
  if not SetIniString('Install', 'OperationId', InstallOperationId, Temporary) then exit;
  if not SetIniString('Install', 'Reset', ResetChoice(), Temporary) then exit;
  if not SetIniString('Install', 'Autostart', AutorunChoice(), Temporary) then exit;
  if not SetIniString('Install', 'Telemetry', TelemetryChoice(), Temporary) then exit;
  if not SetIniString('Install', 'NewProfile', IntToStr(Ord(FreshProfileCandidate)), Temporary) then exit;
  { Atomic replace with write-through; an interrupted copy must block normal GUI. }
  Result := MoveFileExW(Temporary, Pending, 9);
end;

function CompleteInstallMarker(): Boolean;
var
  Pending: String;
begin
  Pending := InstallMarkerPath();
  Result := (GetIniString('Install', 'OperationId', '', Pending) = InstallOperationId) and
    (GetIniString('Install', 'Version', '', Pending) = '{#MyAppVersion}') and
    (CompareText(GetIniString('Install', 'Target', '', Pending), ExpandConstant('{app}')) = 0);
  if Result then Result := RenameFile(Pending,
    ExtractFilePath(Pending) + 'setup-complete-' + InstallOperationId + '.ini');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  if IsPrivateUpdate() then
  begin
    if not AuthorizePrivateSetup('prepare') then
      Result := 'Nie można potwierdzić bezpiecznej aktualizacji. Zamknij Setup i wróć do Przerywnika.';
    exit;
  end;
  if ProbeFailed and PendingUpdateRecoveryInProgress then
  begin
    ProbeFailed := False;
    ProbeDetail := '';
  end;
  if ProbeFailed then
  begin
    Result := ProbeDetail;
    exit;
  end;
  if FileExists(ExpandConstant('{app}\portable.flag')) or
     FileExists(ExpandConstant('{app}\data')) or
     DirExists(ExpandConstant('{app}\data')) then
  begin
    Result := 'Ten folder zawiera wersję przenośną. Wybierz inną lokalizację instalacji; zachowamy pliki portable.';
    exit;
  end;
  if not WizardSilent then
    if MsgBox('Ustawienia instalacji:' + #13#10 + #13#10 +
      'Folder aplikacji: ' + ExpandConstant('{app}') + #13#10 +
      'Ustawienia i historia: ' + FriendlyChoice(ResetChoice()) + #13#10 +
      'Autostart: ' + FriendlyChoice(AutorunChoice()) + #13#10 +
      'Dane diagnostyczne: ' + FriendlyChoice(TelemetryChoice()) + #13#10 + #13#10 +
      'Reset nie usuwa zapisanych kart, obrazów ani dzienników. Przed zmianą utworzymy kopię odzyskania.',
      mbConfirmation, MB_OKCANCEL) <> IDOK then
      Result := 'Instalacja została anulowana.';
  if (Result = '') and PendingUpdateRecoveryInProgress then
  begin
    { A timed-out bridge owns its own recovery process. Never replay it from this Setup instance. }
    PendingUpdateRecovery := False;
    ProbeFailed := False;
    ProbeDetail := '';
    if ProbeExistingProfile() and not PendingUpdateRecovery and not ProbeFailed then
      PendingUpdateRecoveryInProgress := False
    else if PendingUpdateRecovery then
      Result := 'Zakończenie naprawy nie jest jeszcze potwierdzone. Poczekaj chwilę i ponów instalację.'
    else if ProbeDetail <> '' then
      Result := ProbeDetail
    else
      Result := 'Po naprawie nie udało się ponownie potwierdzić stanu profilu. Zachowaj dziennik Setup i uruchom instalator ponownie.';
  end;
  if (Result = '') and PendingUpdateRecovery then
  begin
    PendingUpdateRecovery := False;
    Log('Starting verified recovery of the pending update before Setup locks.');
    if not Exec(MaintenanceExecutable(), '--maintenance recover-update',
        ExtractFileDir(MaintenanceExecutable()), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    begin
      Log('Pending update recovery bridge launch failed (' + IntToStr(ResultCode) + '): ' + SysErrorMessage(ResultCode));
      ProbeFailed := True;
      ProbeDetail := 'Nie udało się uruchomić weryfikacji poprzedniej aktualizacji. Zachowaj dziennik Setup i skontaktuj się z pomocą eplecy.pl.';
      Result := ProbeDetail;
    end
    else if ResultCode = 17 then
    begin
      Log('Pending update recovery continues in the separately owned recovery process.');
      PendingUpdateRecoveryInProgress := True;
      Result := 'Naprawa poprzedniej aktualizacji nadal trwa. Poczekaj na jej zakończenie, a następnie uruchom instalator ponownie.';
    end
    else if (ResultCode <> 0) and (ResultCode <> 9) then
    begin
      Log('Verified pending update recovery returned code ' + IntToStr(ResultCode) + '.');
      ProbeFailed := True;
      ProbeDetail := 'Poprzedniej aktualizacji nie udało się bezpiecznie odzyskać. Setup wstrzymał instalację; nie zresetowaliśmy ustawień ani historii. Zachowaj dziennik i skontaktuj się z pomocą eplecy.pl.';
      Result := ProbeDetail;
    end
    else
    begin
      Log('Pending update bridge returned ' + IntToStr(ResultCode) + '; starting a fresh profile probe.');
      PendingUpdateRecoveryInProgress := True;
      ProbeFailed := False;
      ProbeDetail := '';
      if ProbeExistingProfile() and not PendingUpdateRecovery and not ProbeFailed then
        PendingUpdateRecoveryInProgress := False
      else if PendingUpdateRecovery then
        Result := 'Zakończenie naprawy nie jest jeszcze potwierdzone. Poczekaj chwilę i ponów instalację.'
      else if ProbeDetail <> '' then
        Result := ProbeDetail
      else
        Result := 'Po naprawie nie udało się ponownie potwierdzić stanu profilu. Zachowaj dziennik Setup i uruchom instalator ponownie.';
    end;
  end;
  if Result = '' then
  begin
    if not AcquireUpdateLock() then
      Result := 'Trwa aktualizacja albo inny Setup Przerywnika. Poczekaj na jego zakończenie i spróbuj ponownie.'
    else if not AcquireAppLockGuard() then
    begin
      ReleaseUpdateLock();
      Result := 'Przerywnik jest uruchomiony. Zamknij aplikację i ponów Setup.';
    end
    else if FileExists(ExpandConstant('{localappdata}\eplecy\Przerywnik\updates\pending.json')) then
    begin
      ReleaseAppLockGuard();
      ReleaseUpdateLock();
      Result := 'Najpierw dokończ aktualizację rozpoczętą w aplikacji.';
    end
    else if not BeginInstallMarker() then
    begin
      ReleaseAppLockGuard();
      ReleaseUpdateLock();
      Result := 'Nie można zabezpieczyć instalacji. Jeśli poprzednia została przerwana, wskaż ten sam folder aplikacji i ponów Setup. Pliki pozostały bez zmian.';
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Params: String;
begin
  if CurStep = ssPostInstall then
  begin
    if IsPrivateUpdate() then exit;
    ReleaseAppLockGuard();
    Params := '--maintenance apply --reset ' + ResetChoice() +
      ' --autostart ' + AutorunChoice() + ' --telemetry ' + TelemetryChoice() +
      ' --operation-id ' + InstallOperationId;
    if not Exec(ExpandConstant('{app}\Przerywnik.exe'), Params,
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      RaiseException('Nie udało się wykonać końcowych ustawień. Aplikacja nie została uruchomiona.');
    if ResultCode <> 0 then
      RaiseException('Końcowe ustawienia nie zostały potwierdzone (kod ' + IntToStr(ResultCode) + '). Uruchom instalator ponownie, aby bezpiecznie ponowić autostart.');
    if not SetIniString('Install', 'NewProfile', '0', InstallMarkerPath()) then
      RaiseException('Nie udało się potwierdzić zapisania ustawień profilu. Ponów instalację tym samym instalatorem.');
#ifdef AuthenticodeSignTool
    if not Exec(ExpandConstant('{app}\Przerywnik.exe'),
      '--cache-setup "' + ExpandConstant('{srcexe}') + '"',
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      RaiseException('Nie udało się zachować podpisanej kopii naprawczej. Aplikacja nie została uruchomiona.');
    if ResultCode <> 0 then
      RaiseException('Nie potwierdzono podpisanej kopii naprawczej. Ponów instalację tym samym plikiem.');
#endif
    if not CompleteInstallMarker() then
      RaiseException('Nie potwierdzono zakończenia instalacji. Ponów ten sam instalator w tym samym folderze; aplikacja pozostaje zablokowana do naprawy.');
    ReleaseUpdateLock();
  end;
end;

procedure DeinitializeSetup();
begin
  ReleaseAppLockGuard();
  ReleaseUpdateLock();
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    ReleaseAppLockGuard();
    if not Exec(ExpandConstant('{app}\Przerywnik.exe'),
      '--maintenance apply --reset none --autostart off --telemetry keep --operation-id ' + NewOperationId(),
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
      Log('Nie udało się przekazać autostartu do bezpiecznego sprawdzenia przed odinstalowaniem.')
    else if ResultCode <> 0 then
      Log('Pozostawiono niepotwierdzony wpis autostartu bez zmian. Kod: ' + IntToStr(ResultCode));
  end;
end;

function InitializeUninstall(): Boolean;
begin
  UpdateLockHandle := THandle(-1);
  AppLockGuardHandle := THandle(-1);
  Result := not FileExists(ExpandConstant('{localappdata}\eplecy\Przerywnik\updates\pending.json'));
  if Result then Result := not FileExists(InstallMarkerPath());
  if Result then Result := AcquireUpdateLock();
  if Result then Result := AcquireAppLockGuard();
  if not Result then
  begin
    ReleaseAppLockGuard();
    ReleaseUpdateLock();
    MsgBox('Najpierw zamknij Przerywnika i dokończ ewentualną aktualizację. Nie usunęliśmy plików.', mbError, MB_OK);
  end;
end;

procedure DeinitializeUninstall();
begin
  ReleaseAppLockGuard();
  ReleaseUpdateLock();
end;
