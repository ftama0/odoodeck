; OdooDeck installer hooks (spec: Release). Per-user install; nothing here needs admin rights.
;
; - After install: offer to put the odoodeck CLI (core\odoodeck.exe) on the user's PATH. Silent and passive
;   installs (the in-app updater) and updates skip the question; /ADDTOPATH adds it without asking.
; - Uninstall: take that PATH entry out again (not during an update, which keeps it). OdooDeck's own data
;   (%LOCALAPPDATA%\OdooDeck: state.db, logs, the uv-managed Python) stays unless "Delete the application data"
;   is ticked.
;
; The PATH edit lives in odoodeck-path.ps1, shipped next to the app: NSIS strings are too short to inline it.

!macro ODOODECK_PATH action
  nsExec::Exec 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$INSTDIR\odoodeck-path.ps1" -Action ${action} -Dir "$INSTDIR\core"'
  Pop $0
  SendMessage 0xFFFF 0x1A 0 "STR:Environment" /TIMEOUT=5000 ; HWND_BROADCAST, WM_SETTINGCHANGE
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ClearErrors
  ${GetOptions} $CMDLINE "/ADDTOPATH" $1
  ${IfNot} ${Errors}
    !insertmacro ODOODECK_PATH add
  ${ElseIfNot} ${Silent}
  ${AndIf} $PassiveMode <> 1 ; the in-app updater installs with /P: no questions, and the PATH entry stays as it was
  ${AndIf} $UpdateMode <> 1
    MessageBox MB_YESNO|MB_ICONQUESTION "Add the odoodeck command to your PATH?$\r$\n$\r$\nThen 'odoodeck' works in any new terminal." /SD IDNO IDNO odoodeck_skip_path
      !insertmacro ODOODECK_PATH add
    odoodeck_skip_path:
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  ${If} $UpdateMode <> 1
    !insertmacro ODOODECK_PATH remove
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
    RMDir /r "$LOCALAPPDATA\OdooDeck"
  ${EndIf}
!macroend
