; Sigi installer (Inno Setup 6), built by .github/workflows/build.yml.
; The program file, folder and AppId keep their old name (JARVIS) so every existing install is replaced in place.
; Per-user install: no admin rights needed, and Sigi can update himself. Settings live in %APPDATA%\JARVIS and are never touched here.

#ifndef MyAppVersion
  #define MyAppVersion "0.0"
#endif

[Setup]
AppId={{7E4B2C1A-5D3F-4A8E-9B6C-JARVIS000001}
AppName=Sigi
AppVersion={#MyAppVersion}
AppVerName=Sigi {#MyAppVersion}
AppPublisher=MrSigal
DefaultDirName={localappdata}\Programs\JARVIS
DefaultGroupName=Sigi
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=output
OutputBaseFilename=JARVIS-Setup
SetupIconFile=assets\jarvis.ico
UninstallDisplayIcon={app}\JARVIS.exe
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
; shortcuts from before the name Sigi
Type: files; Name: "{userdesktop}\JARVIS.lnk"
Type: files; Name: "{userprograms}\JARVIS.lnk"

[Files]
Source: "dist\JARVIS\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; the start-with-Windows shortcut is not here: Sigi makes and removes it himself, by his own setting
Name: "{userprograms}\Sigi"; Filename: "{app}\JARVIS.exe"; AppUserModelID: "MrSigal.JARVIS"
Name: "{userdesktop}\Sigi"; Filename: "{app}\JARVIS.exe"; Tasks: desktopicon; AppUserModelID: "MrSigal.JARVIS"

[Run]
; exactly one of these two runs: the checkbox at the end of a normal install, or quietly after a silent update
Filename: "{app}\JARVIS.exe"; Description: "להפעיל את סיגי עכשיו"; Flags: nowait postinstall skipifsilent
Filename: "{app}\JARVIS.exe"; Parameters: "--background"; Flags: nowait skipifnotsilent

[UninstallDelete]
Type: files; Name: "{userstartup}\JARVIS.lnk"
Type: filesandordirs; Name: "{app}"

[Code]
{ Close a running Sigi / JARVIS of any version. No /T: during an update this installer is his child process. }
procedure CloseProgram;
var
  Code: Integer;
begin
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM JARVIS.exe', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    Sleep(1000);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  CloseProgram;
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    CloseProgram;
end;
