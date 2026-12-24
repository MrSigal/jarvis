; Sigi installer (Inno Setup 6), built by .github/workflows/build.yml.
; Per-user install: no admin rights needed, and Sigi can update himself. Settings live in %APPDATA%\Sigi and are never touched here.

#ifndef MyAppVersion
  #define MyAppVersion "0.0"
#endif
; the program Sigi took the place of (removed once, or two of them would answer "היי סיגי")
#define OldKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{7E4B2C1A-5D3F-4A8E-9B6C-JARVIS000001}_is1"

[Setup]
AppId={{B0C6E2F4-93A7-4D15-8E3B-51617A0C7D21}
AppName=Sigi
AppVersion={#MyAppVersion}
AppVerName=Sigi {#MyAppVersion}
AppPublisher=MrSigal
VersionInfoVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\Sigi
DefaultGroupName=Sigi
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=output
OutputBaseFilename=Sigi-Setup
SetupIconFile=assets\sigi.ico
UninstallDisplayIcon={app}\Sigi.exe
UninstallDisplayName=Sigi
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "hebrew"; MessagesFile: "compiler:Languages\Hebrew.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "קיצור דרך על שולחן העבודה"; GroupDescription: "קיצורי דרך:"

[InstallDelete]
; everything the previous version bundled (libraries, page, models); the new files are copied right after
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Sigi\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; the start-with-Windows shortcut is not here: Sigi makes and removes it himself, by his own setting
Name: "{userprograms}\Sigi"; Filename: "{app}\Sigi.exe"; AppUserModelID: "MrSigal.Sigi"
Name: "{userdesktop}\Sigi"; Filename: "{app}\Sigi.exe"; Tasks: desktopicon; AppUserModelID: "MrSigal.Sigi"

[Run]
; exactly one of these two runs: the checkbox at the end of a normal install, or quietly after a silent update
Filename: "{app}\Sigi.exe"; Description: "להפעיל את סיגי עכשיו"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Sigi.exe"; Parameters: "--background"; Flags: nowait skipifnotsilent

[UninstallDelete]
Type: files; Name: "{userstartup}\Sigi.lnk"
Type: filesandordirs; Name: "{app}"

[Code]
{ No /T: during an update this installer is his child process. }
procedure CloseProgram(Exe: String);
var
  Code: Integer;
begin
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM ' + Exe, '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    Sleep(1000);
end;

{ Runs the old program's own uninstaller. Its data folder stays. }
procedure RemoveOld;
var
  Cmd: String;
  Code, I: Integer;
begin
  if not RegQueryStringValue(HKCU, '{#OldKey}', 'UninstallString', Cmd) then
    exit;
  CloseProgram('JARVIS.exe');
  if Exec(RemoveQuotes(Cmd), '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, Code) then
    for I := 1 to 120 do begin
      if not RegKeyExists(HKCU, '{#OldKey}') then
        break;
      Sleep(500);
    end;
  DeleteFile(ExpandConstant('{userstartup}\JARVIS.lnk'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  CloseProgram('Sigi.exe');
  RemoveOld;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    CloseProgram('Sigi.exe');
end;
