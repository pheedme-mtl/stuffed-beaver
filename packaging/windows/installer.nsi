; Stuffed Beaver - NSIS installer for Windows
; Build with:  makensis -DAPP_VERSION=4.5 installer.nsi
; The bundle must already exist at dist\StuffedBeaver (see build_windows.sh).

!include "MUI2.nsh"
!include "FileFunc.nsh"

!ifndef APP_VERSION
  !define APP_VERSION "4.5"
!endif

!define APP_NAME     "Stuffed Beaver"
!define APP_EXE      "StuffedBeaver.exe"
!define COMPANY      "Hakim Industries"
!define REG_KEY      "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_NAME}"
!define BUNDLE_DIR   "..\..\dist\StuffedBeaver"
!define ICON         "..\..\data\stuffed-beaver.ico"

Name "${APP_NAME}"
OutFile "..\..\dist\StuffedBeaver-Setup.exe"
InstallDir "$PROGRAMFILES64\Stuffed Beaver"
InstallDirRegKey HKLM "Software\Hakim Industries\Stuffed Beaver" "InstallDir"
RequestExecutionLevel admin
Unicode True
SetCompressor /SOLID lzma

VIProductVersion "${APP_VERSION}.0.0"
VIAddVersionKey "ProductName"     "${APP_NAME}"
VIAddVersionKey "CompanyName"     "${COMPANY}"
VIAddVersionKey "FileDescription" "${APP_NAME} installer"
VIAddVersionKey "FileVersion"     "${APP_VERSION}"
VIAddVersionKey "ProductVersion"  "${APP_VERSION}"
VIAddVersionKey "LegalCopyright"  "2026 ${COMPANY}"

!define MUI_ICON   "${ICON}"
!define MUI_UNICON "${ICON}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Section "Install"
  SetOutPath "$INSTDIR"
  File /r "${BUNDLE_DIR}\*.*"

  WriteUninstaller "$INSTDIR\Uninstall.exe"

  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Uninstall.lnk" "$INSTDIR\Uninstall.exe"

  WriteRegStr HKLM "${REG_KEY}" "DisplayName"     "${APP_NAME}"
  WriteRegStr HKLM "${REG_KEY}" "DisplayVersion"  "${APP_VERSION}"
  WriteRegStr HKLM "${REG_KEY}" "Publisher"       "${COMPANY}"
  WriteRegStr HKLM "${REG_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${REG_KEY}" "UninstallString" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "${REG_KEY}" "DisplayIcon"     "$INSTDIR\${APP_EXE}"
  WriteRegDWORD HKLM "${REG_KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${REG_KEY}" "NoRepair" 1
  WriteRegStr HKLM "Software\Hakim Industries\Stuffed Beaver" "InstallDir" "$INSTDIR"
SectionEnd

Section "Uninstall"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir /r "$INSTDIR"

  Delete "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\Uninstall.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"

  DeleteRegKey HKLM "${REG_KEY}"
  DeleteRegKey HKLM "Software\Hakim Industries\Stuffed Beaver"
SectionEnd
