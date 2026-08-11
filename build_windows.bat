@echo off
rem Stuffed Beaver - Windows build launcher.
rem Detects MSYS2, then runs build_windows.sh inside the MINGW64 environment.
setlocal

rem --- Locate MSYS2 ----------------------------------------------------------
if "%MSYS2_ROOT%"=="" (
    if exist "C:\msys64" set "MSYS2_ROOT=C:\msys64"
    if exist "C:\msys2"  set "MSYS2_ROOT=C:\msys2"
)
if "%MSYS2_ROOT%"=="" (
    echo ERROR: MSYS2 was not found. Install it from https://www.msys2.org/
    echo        or set the MSYS2_ROOT environment variable before running this script.
    exit /b 1
)
if not exist "%MSYS2_ROOT%\usr\bin\bash.exe" (
    echo ERROR: "%MSYS2_ROOT%" does not look like an MSYS2 installation.
    exit /b 1
)

rem --- Project directory (without trailing backslash) ------------------------
set "PD=%~dp0"
set "PD=%PD:~0,-1%"

echo Building Stuffed Beaver with MSYS2 at %MSYS2_ROOT%
echo Project directory: %PD%

set "MSYSTEM=MINGW64"
"%MSYS2_ROOT%\usr\bin\bash.exe" --login -c "cd \"$(cygpath -u \"%PD%\")\" && bash build_windows.sh"
if errorlevel 1 (
    echo.
    echo Build FAILED.
    exit /b 1
)

echo.
echo Build complete. See dist\ for StuffedBeaver-win64.zip and StuffedBeaver-Setup.exe
endlocal
