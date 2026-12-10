// Pascal code included by pecunia.iss in its [Code] section: the data choice at uninstall, folder checks and the
// removal of a data folder. Kept apart, and parameterised by the folder, so that it can also be exercised on
// synthetic folders. The texts are pecunia.iss's [CustomMessages] (DataIntro, DataChoice, DataWarning, DataUninstall).

const
  // Windows FILE_ATTRIBUTE_REPARSE_POINT: symbolic links, junctions and mount points carry it.
  ReparsePointAttribute = $400;
  // Results of RemoveDataFolder.
  DataRemoved = 0;
  DataPartlyRemoved = 1;
  DataAbsent = 2;
  DataKeptRunning = 3;
  DataKeptUnsafe = 4;

// True when the item at Path itself (not its target) is a reparse point. False when it does not exist.
function IsReparsePoint(const Path: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := False;
  if FindFirst(Path, FindRec) then begin
    try
      Result := (FindRec.Attributes and ReparsePointAttribute) <> 0;
    finally
      FindClose(FindRec);
    end;
  end;
end;

// True unless Path is a plain absolute path on a local drive ("C:\...") in which no existing folder below the drive
// root, nor the item itself, is a reparse point. Network paths, device paths and ".." are refused, not resolved.
function PathCrossesReparsePoint(const Path: String): Boolean;
var
  Current, Rest: String;
  Separator: Integer;
begin
  Result := (Length(Path) < 4) or (Copy(Path, 2, 2) <> ':\') or (Pos('\\', Path) > 0) or (Pos('..', Path) > 0)
    or (Pos('/', Path) > 0) or (Pos('?', Path) > 0) or (Pos('*', Path) > 0) or (Path[Length(Path)] = '\');
  if Result then
    Exit;
  Current := Copy(Path, 1, 2);
  Rest := Copy(Path, 4, MaxInt);
  while (Rest <> '') and not Result do begin
    Separator := Pos('\', Rest);
    if Separator = 0 then
      Separator := Length(Rest) + 1;
    Current := Current + '\' + Copy(Rest, 1, Separator - 1);
    Rest := Copy(Rest, Separator + 1, MaxInt);
    Result := IsReparsePoint(Current);
  end;
end;

// Removes Folder and everything in it, once, without retrying. ProgramMutexes are the names in AppMutex: a copy of
// Pecunia that holds one keeps the data. The caller holds the setup mutex, so no copy can start meanwhile
// (distribution.SETUP_MUTEX). DelTree removes a link found inside the folder without entering it, so nothing outside
// Folder is deleted even if a link appears after the checks below.
function RemoveDataFolder(const Folder, ProgramMutexes: String): Integer;
begin
  if PathCrossesReparsePoint(Folder) then
    Result := DataKeptUnsafe
  else if not DirExists(Folder) then
    Result := DataAbsent
  else if CheckForMutexes(ProgramMutexes) then
    Result := DataKeptRunning
  else if DelTree(Folder, True, True, True) and not DirExists(Folder) then
    Result := DataRemoved
  else
    Result := DataPartlyRemoved;
end;

// The window of the data choice, built but not shown (AskDataRemoval shows it): the data folder, the unticked box,
// the warning, then "Uninstall" and "Cancel". Cancel is also the default button, so Enter and Esc delete nothing;
// only an explicit click on Uninstall accepts the choice. The box starts unticked in every run.
function CreateDataChoiceForm(const Folder: String; var Choice: TNewCheckBox): TSetupForm;
var
  Intro, Warning: TNewStaticText;
  UninstallButton, CancelButton: TNewButton;
  ButtonWidth: Integer;
begin
  // The client size is given unscaled: CreateCustomForm scales it itself (Inno Setup 6.6 and later), while the
  // controls below use ScaleX and ScaleY. KeepSizeX and KeepSizeY: nothing here can use more room.
  Result := CreateCustomForm(460, 200, True, True);
  Result.Caption := FmtMessage(SetupMessage(msgUninstallAppFullTitle), ['Pecunia']);

  Intro := TNewStaticText.Create(Result);
  Intro.Parent := Result;
  Intro.Left := ScaleX(12);
  Intro.Top := ScaleY(12);
  Intro.Width := Result.ClientWidth - ScaleX(24);
  Intro.WordWrap := True;
  Intro.Caption := FmtMessage(CustomMessage('DataIntro'), [Folder]);

  Choice := TNewCheckBox.Create(Result);
  Choice.Parent := Result;
  Choice.Left := ScaleX(12);
  Choice.Top := Intro.Top + Intro.Height + ScaleY(12);
  Choice.Width := Result.ClientWidth - ScaleX(24);
  Choice.Height := ScaleY(20);
  Choice.Caption := CustomMessage('DataChoice');
  Choice.Checked := False;

  Warning := TNewStaticText.Create(Result);
  Warning.Parent := Result;
  Warning.Left := ScaleX(12);
  Warning.Top := Choice.Top + Choice.Height + ScaleY(8);
  Warning.Width := Result.ClientWidth - ScaleX(24);
  Warning.WordWrap := True;
  Warning.Caption := CustomMessage('DataWarning');

  UninstallButton := TNewButton.Create(Result);
  UninstallButton.Parent := Result;
  UninstallButton.Caption := CustomMessage('DataUninstall');
  UninstallButton.ModalResult := mrOk;

  CancelButton := TNewButton.Create(Result);
  CancelButton.Parent := Result;
  CancelButton.Caption := SetupMessage(msgButtonCancel);
  CancelButton.ModalResult := mrCancel;
  CancelButton.Cancel := True;
  CancelButton.Default := True;

  ButtonWidth := Result.CalculateButtonWidth([UninstallButton.Caption, CancelButton.Caption]);
  CancelButton.SetBounds(Result.ClientWidth - ButtonWidth - ScaleX(12), Result.ClientHeight - ScaleY(23 + 12),
    ButtonWidth, ScaleY(23));
  UninstallButton.SetBounds(CancelButton.Left - ButtonWidth - ScaleX(6), CancelButton.Top, ButtonWidth, ScaleY(23));
  Result.ActiveControl := Choice;
end;

// Shows the data choice. False when the user cancels with Cancel, Esc or the close box: Uninstall then stops before
// removing anything. DeleteData is True only when the box was ticked and Uninstall clicked.
function AskDataRemoval(const Folder: String; var DeleteData: Boolean): Boolean;
var
  Form: TSetupForm;
  Choice: TNewCheckBox;
begin
  DeleteData := False;
  Form := CreateDataChoiceForm(Folder, Choice);
  try
    Result := Form.ShowModal = mrOk;
    DeleteData := Result and Choice.Checked;
  finally
    Form.Free;
  end;
end;
