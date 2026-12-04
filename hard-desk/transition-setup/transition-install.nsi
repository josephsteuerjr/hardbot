Unicode true
Name "Взыскание СНГ"
OutFile "${OUTPUT}"
RequestExecutionLevel user
SilentInstall normal
SetCompress off
SetDatablockOptimize off
ShowInstDetails nevershow
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "nsDialogs.nsh"
!include "MUI2.nsh"
Var Mode
Var RestartMode
Var Selection
Var HardChoice
Var SoftChoice
Var BothChoice

Page custom ChooseProducts ConfirmProducts
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"

Function .onInit
    StrCpy $Mode "manual"
    StrCpy $RestartMode "quiet"
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "--updated" $R1
    ${IfNot} ${Errors}
        StrCpy $Mode "auto"
        StrCpy $Selection "approved"
        SetSilent silent
        ClearErrors
        ${GetOptions} $R0 "--force-run" $R1
        ${IfNot} ${Errors}
            StrCpy $RestartMode "restart"
        ${EndIf}
    ${ElseIf} ${Silent}
        SetErrorLevel 19
        Quit
    ${EndIf}
FunctionEnd

Function ChooseProducts
    !insertmacro MUI_HEADER_TEXT "Приложения для Windows" "Выберите, что установить на этом компьютере."
    nsDialogs::Create 1018
    Pop $0
    StrCmp $0 error 0 +2
        Abort
    ${NSD_CreateRadioButton} 12u 12u 90% 14u "Хард"
    Pop $HardChoice
    ${NSD_CreateRadioButton} 12u 34u 90% 14u "Софт"
    Pop $SoftChoice
    ${NSD_CreateRadioButton} 12u 56u 90% 14u "Хард и Софт"
    Pop $BothChoice
    GetDlgItem $0 $HWNDPARENT 1
    SendMessage $0 ${WM_SETTEXT} 0 "STR:Установить"
    nsDialogs::Show
FunctionEnd

Function ConfirmProducts
    ${NSD_GetState} $HardChoice $0
    ${NSD_GetState} $SoftChoice $1
    ${NSD_GetState} $BothChoice $2
    ${If} $0 == ${BST_CHECKED}
        StrCpy $Selection "hard"
    ${ElseIf} $1 == ${BST_CHECKED}
        StrCpy $Selection "soft"
    ${ElseIf} $2 == ${BST_CHECKED}
        StrCpy $Selection "both"
    ${Else}
        MessageBox MB_OK|MB_ICONINFORMATION "Выберите Хард, Софт или оба приложения."
        Abort
    ${EndIf}
FunctionEnd

Section
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=gate.exe "${GATE}"
    File /oname=hard.exe "${HARD}"
    File /oname=soft.exe "${SOFT}"
    ExecWait '"$PLUGINSDIR\gate.exe" "$PLUGINSDIR" ${HARD_HASH} ${SOFT_HASH} "$EXEFILE" ${VERSION} $RestartMode $Mode $Selection' $0
    ${If} $Mode == "manual"
        ${If} $0 == 30
            MessageBox MB_OK|MB_ICONEXCLAMATION "В приложении есть неотправленные операции. Отправьте их и запустите установку снова."
        ${ElseIf} $0 == 29
            MessageBox MB_OK|MB_ICONEXCLAMATION "Закройте Хард и Софт через значки у часов и повторите установку."
        ${ElseIf} $0 == 35
            MessageBox MB_OK|MB_ICONEXCLAMATION "Программы установлены. Часть ярлыков Windows требует повторной установки или закрепления заново."
        ${ElseIf} $0 == 37
            MessageBox MB_OK|MB_ICONEXCLAMATION "Не удалось создать копию записей прежней CRM. Проверьте свободное место и повторите установку."
        ${ElseIf} $0 != 0
        ${AndIf} $0 != 36
            MessageBox MB_OK|MB_ICONEXCLAMATION "Установка остановлена. Код $0."
        ${EndIf}
    ${EndIf}
    SetErrorLevel $0
SectionEnd
