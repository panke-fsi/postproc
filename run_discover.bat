@echo off
rem ===========================================================================
rem  STEP 1 of 3 -- DISCOVER
rem  Pure filesystem scan. Does NOT start Fluent. Takes seconds.
rem  Finds: Fluent installs, Python deps, and the cas/dat naming in the project.
rem  Writes: DISCOVERY.md  +  work\discovered.json (config.py reads it)
rem
rem  Just double-click this file. Nothing to edit first.
rem  (ASCII-only on purpose: cmd.exe decodes .bat with the system ANSI code
rem   page, so UTF-8 Chinese in a .bat turns into garbage commands.)
rem ===========================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo ==========================================================
echo   STEP 1/3  DISCOVER   (read-only, no Fluent, no solving)
echo ==========================================================
echo.

echo.
echo  NOTE  If you CLICK inside this window, Windows console "QuickEdit" mode
echo        FREEZES the whole run until you press Enter or Esc. During the
echo        overnight sweep that can stall it for hours without any sign.
echo        Turn it off: right-click title bar - Properties - untick QuickEdit.
echo        Or simply do not click inside this window while it runs.
echo.
rem ---- locate Python -------------------------------------------------------
set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  py -3 --version >nul 2>&1 && set "PY=py -3"
)
if not defined PY (
  echo STOP: Python not found on PATH.
  echo Install Python 3 ^(tick "Add python.exe to PATH"^) and run this again.
  echo   https://www.python.org/downloads/
  pause
  exit /b 1
)
for /f "delims=" %%V in ('%PY% --version 2^>^&1') do echo Python: %%V

rem ---- dependencies --------------------------------------------------------
echo.
echo Checking numpy / matplotlib ...
%PY% -c "import numpy, matplotlib" >nul 2>&1
if errorlevel 1 (
  echo   missing -- installing now ^(needs internet, ~1 min^) ...
  %PY% -m pip install --quiet --disable-pip-version-check numpy matplotlib
  if errorlevel 1 (
    echo.
    echo STOP: pip install failed. Check the network / proxy, then retry:
    echo   %PY% -m pip install numpy matplotlib
    pause
    exit /b 1
  )
  echo   installed.
) else (
  echo   already present.
)

rem ---- scan ----------------------------------------------------------------
echo.
%PY% discover.py %*
if errorlevel 1 (
  echo.
  echo Discovery failed. If the project path is wrong, either edit
  echo PROJECT_ROOT in config.py, or rerun as:
  echo   run_discover.bat --root "D:\path\to\project"
  pause
  exit /b 1
)

echo.
echo ==========================================================
echo   Done. Read DISCOVERY.md, then run:  run_probe.bat
echo ==========================================================
echo.
pause
exit /b 0
