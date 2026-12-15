@echo off

:: 检查管理员权限，未提权时通过 UAC 重新启动本脚本
powershell -NoProfile -Command "if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 0 } else { exit 1 }"
if errorlevel 1 (
    powershell -NoProfile -Command "try { Start-Process -FilePath '%~f0' -Verb RunAs -ErrorAction Stop; exit 0 } catch { Write-Host '[ERROR] Administrator elevation was cancelled or failed.'; exit 1 }"
    exit /b
)

mode con cols=60 lines=30
title fuckace
color 0A

:: ======== 启动时删除的文件夹（每行一个，保留双引号，可增删） ========
for %%D in (
    "D:\Game\Tencent\英雄联盟(26)\Cross"
    "D:\Game\Tencent\英雄联盟(26)\WeGameLauncher"
    "D:\Game\Tencent\英雄联盟(26)\Cross\LiveUpdate"
    "D:\Game\Tencent\英雄联盟(26)\LeagueClient\NetworkAssist"
    "D:\Game\Tencent\英雄联盟(26)\LeagueClient\FeedBack"
    "C:\Program Files (x86)\yxq_nethelper"
) do (
    if exist "%%~D\" rd /s /q "%%~D"
)
:: ==================================================

echo =========================================
echo  设置进程优先级为低，绑定最后一个CPU核心
echo =========================================
echo.

:: ======== 在这里修改进程名 ========
set "progress1=SGuard64.exe"
set "progress2=SGuardSvc64.exe"
:: ===========================

:: 获取CPU核心数
for /f "usebackq delims=" %%a in (`powershell -Command "& {Get-CimInstance Win32_ComputerSystem | Select-Object -ExpandProperty NumberOfLogicalProcessors}" 2^>nul`) do set "core_count=%%a"
if "%core_count%"=="" set "core_count=4"

set /a "last_core=core_count-1"
set /a "mask=1 << last_core"

echo [INFO] 检测到 %core_count% 个逻辑CPU核心
echo [INFO] 将使用最后一个核心: %last_core%
echo.

:: 任何失败都会导致整个脚本退出
for %%p in (%progress1% %progress2%) do (
    call :process "%%p"
    if errorlevel 1 exit /b 1
)

echo =========================================
echo   操作完成
echo =========================================
exit /b 0

:: ------------------------------------------------------------
:process
set "proc_name=%~1"

:: 检查进程是否存在
echo [INFO] 等待 %proc_name% 启动 ...
:wait_for_process
tasklist /fi "imagename eq %proc_name%" | find /i "%proc_name%" >nul
if errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto wait_for_process
)

:: 设置优先级
echo [INFO] %proc_name% 设置优先级为低
wmic process where name="%proc_name%" call setpriority 64 >nul 2>&1
if errorlevel 1 (
    echo [ERROR] %proc_name% 设置优先级失败
    pause >nul
    exit /b 1
)

:: 设置CPU相关性
echo [INFO] %proc_name% 绑定核心  %last_core%
powershell -ExecutionPolicy Bypass -Command "Get-Process -Name '%~n1' -ErrorAction SilentlyContinue | ForEach-Object { $_.ProcessorAffinity = %mask% }" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] %proc_name% 绑定核心  %last_core% 失败
    pause >nul
    exit /b 1
)

echo.
exit /b 0