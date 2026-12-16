@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist "Steam倒余额助手.exe" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$WshShell = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$ExePath = Join-Path $PWD 'Steam倒余额助手.exe'; " ^
    "$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop 'Steam倒余额助手.lnk')); " ^
    "$Shortcut.TargetPath = $ExePath; " ^
    "$Shortcut.WorkingDirectory = $PWD.Path; " ^
    "$Shortcut.IconLocation = ($ExePath + ',0'); " ^
    "$Shortcut.Description = 'Steam 倒余额助手 - CS2 实盘比价与智能推荐'; " ^
    "$Shortcut.Save();"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$WshShell = New-Object -ComObject WScript.Shell; " ^
    "$Desktop = [Environment]::GetFolderPath('Desktop'); " ^
    "$IconPath = Join-Path $PWD 'app\static\assets\app_icon.ico'; " ^
    "$Shortcut = $WshShell.CreateShortcut((Join-Path $Desktop 'Steam倒余额助手.lnk')); " ^
    "$Shortcut.TargetPath = 'wscript.exe'; " ^
    "$Shortcut.Arguments = '\"' + (Join-Path $PWD '启动倒余额助手.vbs') + '\"'; " ^
    "$Shortcut.WorkingDirectory = $PWD.Path; " ^
    "if (Test-Path $IconPath) { $Shortcut.IconLocation = $IconPath }; " ^
    "$Shortcut.Description = 'Steam 倒余额助手 - CS2 实盘比价与智能推荐'; " ^
    "$Shortcut.Save();"
)

if errorlevel 1 (
  echo 创建桌面快捷方式失败。
) else (
  echo 已在桌面创建快捷方式：Steam倒余额助手.lnk
)
pause
