; Inno Setup script for Silicon Pen BOM Studio (Free)
#define MyAppName "Silicon Pen BOM Studio"
#define MyAppVersion "2.0.1"
#define MyAppPublisher "Silicon Pen (Rishi Srivastava)"
#define MyAppURL "https://www.siliconpen.com"
#define MyAppExeName "BOMCostOptimizer.exe"

[Setup]
AppId={{B4E2D9C1-7F8A-4D5C-9E3B-1A2B3C4D5E00}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\SiliconPenBOMStudio
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=SiliconPenBOMStudio_Free_Setup
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "dist\BOMCostOptimizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  PrefsFile: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    PrefsFile := ExpandConstant('{userprofile}\.siliconpen_bom_prefs.json');
    if FileExists(PrefsFile) then
    begin
      if MsgBox('Also remove saved app preferences (subscribe reminder state)?',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DeleteFile(PrefsFile);
      end;
    end;
  end;
end;
