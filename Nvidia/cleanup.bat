@echo off
setlocal EnableExtensions DisableDelayedExpansion
title NVIDIA and Steam shader cache cleanup

rem Exit Steam, games and GPU applications before running this script.
rem Only folder CONTENTS are removed. Configured folders are kept.
rem Configure absolute local paths below. Keep indexes consecutive.
rem When adding or removing an entry, update CACHE_COUNT as well.

set "CACHE_COUNT=4"
set "CACHE[0]=%LOCALAPPDATA%\NVIDIA\DXCache"
set "CACHE[1]=%LOCALAPPDATA%\NVIDIA\GLCache"
set "CACHE[2]=%LOCALAPPDATA%\NVIDIA Corporation\NV_Cache"
set "CACHE[3]=d:\game\steam\steamapps\shadercache"

if not defined LOCALAPPDATA goto EnvironmentError
set /a "CACHE_LAST=CACHE_COUNT-1"
set "CACHE_ISSUES=0"
echo NVIDIA and Steam shader cache cleanup
echo Only the contents of the configured folders will be deleted.
echo.
setlocal EnableDelayedExpansion
for /l %%I in (0,1,!CACHE_LAST!) do (
    set "CACHE_TARGET=!CACHE[%%I]!"
    call :ClearCache
    if errorlevel 1 set /a CACHE_ISSUES+=1 >nul
)
echo.
echo Finished. Folders with errors or safety skips: !CACHE_ISSUES!
echo If you manually disabled Shader Cache Size, restore Driver Default.
set "CACHE_EXIT=0"
if not "!CACHE_ISSUES!"=="0" set "CACHE_EXIT=1"
:pause
exit /b !CACHE_EXIT!

:ClearCache
setlocal DisableDelayedExpansion
if not defined CACHE_TARGET goto InvalidPath
rem Reject relative paths, UNC paths and wildcard patterns.
if not "%CACHE_TARGET:~1,2%"==":\" goto InvalidPath
for /f "tokens=1 delims=*?" %%P in ("%CACHE_TARGET%") do if not "%%P"=="%CACHE_TARGET%" goto InvalidPath
for %%P in ("%CACHE_TARGET%") do set "CACHE_DIR=%%~fP"
for %%P in ("%CACHE_DIR%") do set "CACHE_ROOT=%%~dP\"
if /i "%CACHE_DIR%"=="%CACHE_ROOT%" goto InvalidPath
if "%CACHE_DIR:~-1%"=="\" set "CACHE_DIR=%CACHE_DIR:~0,-1%"
rem Reject broad user and system folders, even if configured by mistake.
for %%P in ("%SystemRoot%" "%ProgramFiles%" "%ProgramFiles(x86)%" "%ProgramData%" "%USERPROFILE%" "%LOCALAPPDATA%" "%APPDATA%") do if /i "%CACHE_DIR%"=="%%~fP" goto InvalidPath
if not exist "%CACHE_DIR%\." goto MissingFolder
pushd "%CACHE_DIR%" >nul 2>&1
if errorlevel 1 goto AccessError
popd

rem Reject a reparse point in the target or any of its parent folders.
set "CACHE_CHECK=%CACHE_DIR%"
:CheckParents
for %%P in ("%CACHE_CHECK%") do set "CACHE_ATTR=%%~aP"
if not "%CACHE_ATTR:l=%"=="%CACHE_ATTR%" goto LinkedFolder
for %%P in ("%CACHE_CHECK%\..") do set "CACHE_PARENT=%%~fP"
if /i "%CACHE_CHECK%"=="%CACHE_PARENT%" goto CheckChildren
set "CACHE_CHECK=%CACHE_PARENT%"
goto CheckParents

:CheckChildren
rem Skip the entire target if a nested junction or symbolic link exists.
dir /a:l /s /b "%CACHE_DIR%\*" 2>nul | findstr /r "." >nul
if not errorlevel 1 goto LinkedFolder

echo [CLEAN] "%CACHE_DIR%"
del /f /s /q /a "%CACHE_DIR%\*" >nul 2>&1
for /f "eol=| delims=" %%D in ('dir /a:d /b "%CACHE_DIR%" 2^>nul') do rd /s /q "%CACHE_DIR%\%%D" >nul 2>&1
rem Report remaining contents instead of claiming a complete cleanup.
dir /a /b "%CACHE_DIR%" 2>nul | findstr /r "." >nul
if not errorlevel 1 goto RemainingFiles
echo [OK] Folder contents cleared.
echo.
endlocal
exit /b 0

:MissingFolder
echo [SKIP] Folder not found: "%CACHE_DIR%"
echo.
endlocal
exit /b 0

:InvalidPath
echo [SKIP] Unsafe, empty or unsupported path: "%CACHE_TARGET%"
echo.
endlocal
exit /b 1

:LinkedFolder
echo [SKIP] A junction or symbolic link was found in or above: "%CACHE_DIR%"
echo.
endlocal
exit /b 1

:AccessError
echo [SKIP] Cannot access folder: "%CACHE_DIR%"
echo.
endlocal
exit /b 1

:RemainingFiles
echo [PARTIAL] Some contents could not be removed, possibly because they are in use.
echo.
endlocal
exit /b 1

:EnvironmentError
echo [ERROR] LOCALAPPDATA is not defined. Nothing was deleted.
pause
exit /b 1
