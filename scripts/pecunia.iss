; Inno Setup 6 script for the installed distribution of Pecunia (see docs/UPDATES.md, "Inno Setup contract").
; Compiled by scripts/package.py, which passes the defines below; it is not meant to be compiled by hand.
;   AppVersion      product version, from pecunia/version.py
;   NumericVersion  the same as four numbers, for the Windows file properties
;   BundleDir       the PyInstaller onedir folder that also becomes the portable ZIP
;   LabelFile       pecunia-distribution.json with the "installed" label
;   OutputDir, OutputBaseFilename  where the installer is written
; Setup never touches the data folder (%LOCALAPPDATA%\Pecunia of each Windows account): profiles, backups and
; preferences are not program files. Uninstall removes it only when the user asks for it, see the end of [Code].

#ifndef AppVersion
  #error Compile with scripts/package.py
#endif

[Setup]
; Must never change: Setup finds the previous installation by it, and pecunia/distribution.py (INNO_APP_ID) reads
; the uninstall entry ...\Uninstall\<AppId>_is1 under HKCU or HKLM. The doubled brace is Inno Setup's escape for "{".
AppId={{5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40}
AppName=Pecunia
AppVersion={#AppVersion}
AppPublisher=Flactarus
AppPublisherURL=https://github.com/stelligera/pecunia
AppSupportURL=https://github.com/stelligera/pecunia
VersionInfoVersion={#NumericVersion}
VersionInfoProductName=Pecunia
VersionInfoCopyright=© 2026 Flactarus
; Installation for the current user, without elevation, unless the user chooses "for all users" in Setup's own
; dialog (or with /ALLUSERS): then Setup and Uninstall run as administrator, the program goes to Program Files and the
; uninstall entry to HKLM. Pecunia itself always runs unelevated, with each account's own data folder. A later Setup
; reuses the mode of the existing installation; InitializeSetup refuses a second installation in the other mode.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UsePreviousPrivileges=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; {autopf} is %LOCALAPPDATA%\Programs for the current user and the 64-bit Program Files for all users; an upgrade
; reuses the previous folder. Shortcuts use {group} and {autodesktop}, which follow the same mode.
DefaultDirName={autopf}\Pecunia
UsePreviousAppDir=yes
DefaultGroupName=Pecunia
DisableProgramGroupPage=yes
; Setup and Uninstall stop while any copy of Pecunia, in any Windows session, holds these mutexes
; (distribution.PROGRAM_MUTEX) and ask the user to exit it. Pecunia is never closed by Setup: Restart Manager closing
; is off, and nothing is restarted.
AppMutex=Pecunia-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40,Global\Pecunia-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40
CloseApplications=no
RestartApplications=no
UninstallDisplayName=Pecunia
; The owner's icon for Setup and Uninstall; Pecunia.exe carries the same icon for the shortcuts and the entry in
; Installed apps.
SetupIconFile=..\web\assets\pecunia.ico
UninstallDisplayIcon={app}\Pecunia.exe
WizardStyle=modern
ShowLanguageDialog=auto
Compression=lzma2/max
SolidCompression=yes
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[CustomMessages]
english.DataFolderConflict=Pecunia cannot be installed in its data folder or in a folder that contains it (%1). Choose another folder.
italian.DataFolderConflict=Pecunia non può essere installato nella propria cartella dei dati né in una cartella che la contiene (%1). Scegli un'altra cartella.
english.SharedFolderOutsideProgramFiles=An installation for all users must be in a folder inside %1, which only administrators can change. Choose another folder.
italian.SharedFolderOutsideProgramFiles=Un'installazione per tutti gli utenti deve trovarsi in una cartella dentro %1, che solo gli amministratori possono modificare. Scegli un'altra cartella.
english.FolderIsLink=The chosen folder, or a folder above it, is a link, a junction or a network location. Choose another folder.
italian.FolderIsLink=La cartella scelta, o una cartella che la contiene, è un collegamento, una giunzione o un percorso di rete. Scegli un'altra cartella.
english.InstalledForAllUsers=Pecunia is already installed for all users of this computer. Run Setup again and choose the installation for all users, or uninstall that copy first.
italian.InstalledForAllUsers=Pecunia è già installato per tutti gli utenti di questo computer. Esegui di nuovo il programma di installazione e scegli l'installazione per tutti gli utenti, oppure disinstalla prima quella copia.
english.InstalledForCurrentUser=Pecunia is already installed only for you. Run Setup again and choose the installation only for you, or uninstall that copy first.
italian.InstalledForCurrentUser=Pecunia è già installato solo per te. Esegui di nuovo il programma di installazione e scegli l'installazione solo per te, oppure disinstalla prima quella copia.
english.PecuniaStarted=Pecunia was started while Setup was preparing. Exit Pecunia, then run Setup again.
italian.PecuniaStarted=Pecunia è stato avviato mentre il programma di installazione si preparava. Chiudi Pecunia, poi esegui di nuovo il programma di installazione.
english.DataIntro=Your personal data will be kept in the following folder:%n%n%1
italian.DataIntro=I tuoi dati personali verranno conservati nella seguente cartella:%n%n%1
english.DataChoice=Also delete Pecunia's personal data
italian.DataChoice=Elimina anche i dati personali di Pecunia
english.DataWarning=Warning: deletion is irreversible and also affects data used by the Portable edition. Keep any backups in a different folder.
italian.DataWarning=Attenzione: l'eliminazione è irreversibile e riguarda anche i dati utilizzati dalla versione Portable. Conserva eventuali backup in un'altra cartella.
english.DataUninstall=Uninstall
italian.DataUninstall=Disinstalla
english.DataPartlyRemoved=Some personal Pecunia data could not be deleted and are still in %1. Nothing will be retried; you can delete what remains yourself.
italian.DataPartlyRemoved=Alcuni dati personali di Pecunia non sono stati eliminati e si trovano ancora in %1. Non verrà fatto alcun altro tentativo; puoi eliminare tu ciò che resta.
english.DataKeptRunning=Your personal Pecunia data have been kept: a copy of Pecunia is running.
italian.DataKeptRunning=I tuoi dati personali di Pecunia sono stati conservati: una copia di Pecunia è in esecuzione.
english.DataKeptUnsafe=Your personal Pecunia data have been kept: their folder could not be confirmed as an ordinary folder of this Windows account.
italian.DataKeptUnsafe=I tuoi dati personali di Pecunia sono stati conservati: non è stato possibile confermare che la loro cartella sia una cartella ordinaria di questo account Windows.
english.DataKeptProgram=Your personal Pecunia data have been kept because the program could not be removed completely.
italian.DataKeptProgram=I tuoi dati personali di Pecunia sono stati conservati perché non è stato possibile rimuovere completamente il programma.
english.DataKeptElevated=Personal Pecunia data have been kept. Pecunia was removed with administrator rights, so the personal data of each Windows account stay in that account's own folder (%%LOCALAPPDATA%%\Pecunia). Only that account can delete them.
italian.DataKeptElevated=I dati personali di Pecunia sono stati conservati. Pecunia è stato rimosso con diritti di amministratore, quindi i dati personali di ogni account Windows restano nella cartella di quell'account (%%LOCALAPPDATA%%\Pecunia). Solo quell'account può eliminarli.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; The same files as the portable ZIP; only the distribution label differs.
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#LabelFile}"; DestDir: "{app}"; DestName: "pecunia-distribution.json"; Flags: ignoreversion

[Icons]
Name: "{group}\Pecunia"; Filename: "{app}\Pecunia.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Pecunia"; Filename: "{app}\Pecunia.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; Offered on the last page; starting the new version stays the user's choice. Never offered by an elevated Setup,
; which could only start Pecunia elevated (Pecunia always runs with the user's normal rights).
Filename: "{app}\Pecunia.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Pecunia}"; Flags: nowait postinstall skipifsilent; Check: not IsAdmin

[Code]
#include "pecunia-data.iss"

const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40}_is1';
  ProgramMutexes = 'Pecunia-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40,Global\Pecunia-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40';
  // distribution.SETUP_MUTEX: Pecunia does not start while it exists, in this session or globally.
  SetupMutexName = 'PecuniaSetup-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40';

var
  SetupMutexes: array of THandle;
  // The answer given in the data choice of this run. It lives only in this process and is never stored.
  DataRemovalRequested: Boolean;

function CreateMutexW(Attributes: Integer; InitialOwner: Boolean; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

// Holds the setup mutex in both namespaces until ReleaseSetupMutex or the end of the process. Default security: a
// Pecunia of another account cannot open it and, for that reason too, does not start (distribution.installer_running).
procedure HoldSetupMutex;
begin
  SetArrayLength(SetupMutexes, 2);
  SetupMutexes[0] := CreateMutexW(0, False, SetupMutexName);
  SetupMutexes[1] := CreateMutexW(0, False, 'Global\' + SetupMutexName);
end;

procedure ReleaseSetupMutex;
var
  Index: Integer;
begin
  for Index := 0 to GetArrayLength(SetupMutexes) - 1 do
    if SetupMutexes[Index] <> 0 then
      CloseHandle(SetupMutexes[Index]);
  SetArrayLength(SetupMutexes, 0);
end;

// True when Path is Folder itself or lies inside it (case-insensitive, as on NTFS).
function IsSameOrInside(const Path, Folder: String): Boolean;
var
  P, F: String;
begin
  P := AddBackslash(AnsiLowercase(ExpandFileName(Path)));
  F := AddBackslash(AnsiLowercase(ExpandFileName(Folder)));
  Result := Copy(P, 1, Length(F)) = F;
end;

// The program folder and the data folder must stay apart in both directions, whatever folder the user chooses.
function DataFolderConflict(const AppDir: String): Boolean;
var
  DataDir: String;
begin
  DataDir := ExpandConstant('{localappdata}\Pecunia');
  Result := IsSameOrInside(AppDir, DataDir) or IsSameOrInside(DataDir, AppDir);
end;

// Why AppDir cannot hold Pecunia, or '' when it can. For all users, the program must sit in a folder that standard
// users cannot change, because every account runs it: only a folder inside Program Files is accepted.
function ProgramFolderProblem(const AppDir: String): String;
var
  ProgramFiles: String;
begin
  Result := '';
  ProgramFiles := ExpandConstant('{commonpf64}');
  if DataFolderConflict(AppDir) then
    Result := FmtMessage(CustomMessage('DataFolderConflict'), [ExpandConstant('{localappdata}\Pecunia')])
  else if IsAdminInstallMode and (not IsSameOrInside(AppDir, ProgramFiles)
      or (CompareText(RemoveBackslash(ExpandFileName(AppDir)), RemoveBackslash(ProgramFiles)) = 0)) then
    Result := FmtMessage(CustomMessage('SharedFolderOutsideProgramFiles'), [ProgramFiles])
  else if PathCrossesReparsePoint(RemoveBackslashUnlessRoot(ExpandFileName(AppDir))) then
    Result := CustomMessage('FolderIsLink');
end;

// No second installation in the other mode: an existing installation keeps its mode (UsePreviousPrivileges), and
// a change of mode would need its own procedure. Elevated, HKCU is the administrator's own.
function InitializeSetup: Boolean;
var
  Own, Other: Boolean;
begin
  if IsAdminInstallMode then begin
    Own := RegKeyExists(HKLM64, UninstallKey);
    Other := RegKeyExists(HKCU, UninstallKey);
  end else begin
    Own := RegKeyExists(HKCU, UninstallKey);
    Other := RegKeyExists(HKLM64, UninstallKey);
  end;
  Result := Own or not Other;
  if not Result then begin
    if IsAdminInstallMode then
      SuppressibleMsgBox(CustomMessage('InstalledForCurrentUser'), mbError, MB_OK, IDOK)
    else
      SuppressibleMsgBox(CustomMessage('InstalledForAllUsers'), mbError, MB_OK, IDOK);
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Problem: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    Problem := ProgramFolderProblem(WizardDirValue);
    if Problem <> '' then begin
      MsgBox(Problem, mbError, MB_OK);
      Result := False;
    end;
  end;
end;

// Also covers a folder given with /DIR or reused from a previous installation, when the page is skipped. Then the
// setup mutex is taken and, only after that, running copies are looked for again: AppMutex is checked when Setup
// starts, and Pecunia may have been started since. From here on a new copy stops at once (see app.main).
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := ProgramFolderProblem(ExpandConstant('{app}'));
  if Result = '' then begin
    HoldSetupMutex;
    if CheckForMutexes(ProgramMutexes) then begin
      ReleaseSetupMutex;
      Result := CustomMessage('PecuniaStarted');
    end;
  end;
end;

// Released once the files are in place, so that Pecunia can be started from the last page.
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    ReleaseSetupMutex;
end;

// Uninstall holds the setup mutex until it ends; its AppMutex check comes after this, so every copy started from
// now on either is seen by that check or stops by itself.
function InitializeUninstall: Boolean;
begin
  HoldSetupMutex;
  Result := True;
end;

// This account's data folder: Windows' local application data folder, which must also be what %LOCALAPPDATA% names
// (pecunia/profiles.py reads that variable), plus 'Pecunia'.
function OwnDataFolder: String;
begin
  Result := AddBackslash(ExpandConstant('{localappdata}')) + 'Pecunia';
end;

// True when OwnDataFolder can be deleted safely: the two names of the local application data folder agree, and no
// folder on the way is a link or junction. RemoveDataFolder checks links again right before deleting.
function OwnDataFolderConfirmed: Boolean;
begin
  Result := (CompareText(RemoveBackslash(ExpandConstant('{localappdata}')),
      RemoveBackslash(GetEnv('LOCALAPPDATA'))) = 0)
    and not PathCrossesReparsePoint(OwnDataFolder);
end;

// The data choice, asked once Inno Setup's own confirmation has been accepted and before anything is removed. Only
// in an interactive, unelevated uninstall, and only when this account's data folder exists and is confirmed: an
// elevated process may belong to another account than the user who asked, so it cannot know whose data folder would
// be meant. Cancelling stops Uninstall here: Abort is honoured in usAppMutexCheck and nothing has been removed yet.
procedure AskDataChoice;
begin
  DataRemovalRequested := False;
  if IsAdminInstallMode or IsAdmin or not DirExists(OwnDataFolder) or not OwnDataFolderConfirmed then
    Exit;
  if not AskDataRemoval(OwnDataFolder, DataRemovalRequested) then
    Abort;
end;

// After the program files are gone: deletes the data folder if the user asked for it, after checking everything
// again. A successful deletion adds no message (Inno Setup's own final message follows); a deletion that did not
// happen, or happened only in part, is reported once. The cases where no choice was offered are explained here too.
procedure FinishDataChoice;
begin
  if IsAdminInstallMode or IsAdmin then begin
    MsgBox(FmtMessage(CustomMessage('DataKeptElevated'), []), mbInformation, MB_OK);
    Exit;
  end;
  if not DirExists(OwnDataFolder) then
    Exit;
  if not OwnDataFolderConfirmed then begin
    MsgBox(CustomMessage('DataKeptUnsafe'), mbInformation, MB_OK);
    Exit;
  end;
  if not DataRemovalRequested then
    Exit;
  if FileExists(ExpandConstant('{app}\Pecunia.exe')) then begin
    MsgBox(CustomMessage('DataKeptProgram'), mbInformation, MB_OK);
    Exit;
  end;
  case RemoveDataFolder(OwnDataFolder, ProgramMutexes) of
    DataPartlyRemoved: MsgBox(FmtMessage(CustomMessage('DataPartlyRemoved'), [OwnDataFolder]), mbError, MB_OK);
    DataKeptRunning: MsgBox(CustomMessage('DataKeptRunning'), mbInformation, MB_OK);
    DataKeptUnsafe: MsgBox(CustomMessage('DataKeptUnsafe'), mbInformation, MB_OK);
  end;
end;

// A silent uninstall never asks and never deletes data.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if UninstallSilent then
    Exit;
  case CurUninstallStep of
    usAppMutexCheck: AskDataChoice;
    usPostUninstall: FinishDataChoice;
  end;
end;
