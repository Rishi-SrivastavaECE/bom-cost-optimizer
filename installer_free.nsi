; NSIS installer script for Silicon Pen BOM Studio (Free)
; Licensed free for personal & commercial use via NSIS (zlib/libpng license).
; Compile with: makensis installer_free.nsi

!include "MUI2.nsh"
!include "FileFunc.nsh"

!define APP_NAME "Silicon Pen BOM Studio"
!define APP_VERSION "2.0.1"
!define APP_PUBLISHER "Silicon Pen (Rishi Srivastava)"
!define APP_URL "https://www.siliconpen.com"
!define APP_EXE "BOMCostOptimizer.exe"
!define REG_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\SiliconPenBOMStudioFree"

Name "${APP_NAME} ${APP_VERSION}"
OutFile "dist\SiliconPenBOMStudio_Free_Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\SiliconPenBOMStudio"
InstallDirRegKey HKCU "${REG_KEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
Unicode true

; Branding
!define MUI_ICON "assets\app.ico"
!define MUI_UNICON "assets\app.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APP_NAME}"

; Installer pages
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

; Uninstaller pages
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Section "${APP_NAME} (required)" SecMain
    SectionIn RO
    SetOutPath "$INSTDIR"
    File /r "dist\BOMCostOptimizer\*.*"

    ; Store uninstaller & Windows Apps & Features metadata
    WriteUninstaller "$INSTDIR\Uninstall.exe"

    WriteRegStr HKCU "${REG_KEY}" "DisplayName" "${APP_NAME}"
    WriteRegStr HKCU "${REG_KEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${REG_KEY}" "Publisher" "${APP_PUBLISHER}"
    WriteRegStr HKCU "${REG_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
    WriteRegStr HKCU "${REG_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${REG_KEY}" "UninstallString" "$\"$INSTDIR\Uninstall.exe$\""
    WriteRegStr HKCU "${REG_KEY}" "QuietUninstallString" "$\"$INSTDIR\Uninstall.exe$\" /S"
    WriteRegStr HKCU "${REG_KEY}" "URLInfoAbout" "${APP_URL}"
    WriteRegDWORD HKCU "${REG_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${REG_KEY}" "NoRepair" 1

    ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
    IntFmt $0 "0x%08X" $0
    WriteRegDWORD HKCU "${REG_KEY}" "EstimatedSize" "$0"

    ; Start Menu shortcuts
    CreateDirectory "$SMPROGRAMS\${APP_NAME}"
    CreateShortcut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}"
    CreateShortcut "$SMPROGRAMS\${APP_NAME}\Uninstall ${APP_NAME}.lnk" "$INSTDIR\Uninstall.exe" "" "$INSTDIR\Uninstall.exe"
SectionEnd

Section /o "Desktop Shortcut" SecDesktop
    CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\${APP_EXE}"
SectionEnd

LangString DESC_SecMain ${LANG_ENGLISH} "Install ${APP_NAME} (${APP_VERSION}) to your user folder (no admin rights needed)."
LangString DESC_SecDesktop ${LANG_ENGLISH} "Create a shortcut on your Desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
    !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} $(DESC_SecMain)
    !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} $(DESC_SecDesktop)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
    ; Remove installed files & shortcuts
    RMDir /r "$INSTDIR"
    RMDir /r "$SMPROGRAMS\${APP_NAME}"
    Delete "$DESKTOP\${APP_NAME}.lnk"
    DeleteRegKey HKCU "${REG_KEY}"

    ; Optional clean removal of saved prefs & app window cache
    IfFileExists "$PROFILE\.siliconpen_bom_prefs.json" 0 +3
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also remove your saved app preferences (subscribe reminder state)?$\r$\nChoose No if you plan to reinstall or upgrade later." IDNO +2
    Delete "$PROFILE\.siliconpen_bom_prefs.json"

    RMDir /r "$LOCALAPPDATA\SiliconPenBOMStudio\window_free"
    Delete "$LOCALAPPDATA\SiliconPenBOMStudio\launcher_free.log"
SectionEnd
