@echo off
setlocal EnableExtensions
title RaidR Recompiler
cd /d "%~dp0"

set "NO_PAUSE=0"
if /I "%~1"=="--nopause" set "NO_PAUSE=1"

:: Locate Python interpreter (.venv first, then PATH, then Windows py launcher)
set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    set "PY_CMD=.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=python"
    ) else (
        where py >nul 2>&1
        if not errorlevel 1 (
            py -3 --version >nul 2>&1
            if not errorlevel 1 set "PY_CMD=py -3"
        )
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python is not installed or not found on PATH.
    echo Install Python 3.11+ or create a .venv first.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

:: Verify PyInstaller is installed for this Python interpreter
%PY_CMD% -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] PyInstaller is not installed for: %PY_CMD%
    echo Install it with: %PY_CMD% -m pip install pyinstaller
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

if not exist "RaidR.spec" (
    echo [ERROR] RaidR.spec not found in %cd%
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

:: Ensure RaidR.exe is not locking dist\RaidR.exe before overwriting
tasklist /FI "IMAGENAME eq RaidR.exe" 2>nul | find /I "RaidR.exe" >nul
if not errorlevel 1 (
    echo Closing running RaidR.exe so dist\RaidR.exe can be updated...
    taskkill /IM RaidR.exe /T /F >nul 2>&1
    timeout /t 1 /nobreak >nul
)

echo.
echo Compiling RaidR.exe from RaidR.spec...
echo.
%PY_CMD% -m PyInstaller --noconfirm --clean RaidR.spec
if errorlevel 1 (
    echo.
    echo [FAILED] Compilation failed. Review the error output above.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

if not exist "dist\RaidR.exe" (
    echo.
    echo [FAILED] Build finished without producing dist\RaidR.exe.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo.
echo [SUCCESS] Compiled dist\RaidR.exe cleanly.
for %%I in ("dist\RaidR.exe") do echo Output: %%~fI (%%~zI bytes)
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 0
