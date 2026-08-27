@echo off
rem ===========================================================================
rem  STEP 2 of 3 -- PROBE
rem  Reads ONE cas+dat pair with Fluent. Read-only, never solves (SPEC R1).
rem  Produces ENVIRONMENT.md: zone names, domain extents, monitor-plane area,
rem  winding volumes, and the MASS_SCALE / SIGN_CONVENTION verdicts.
rem
rem  Run run_discover.bat first. Nothing to edit by hand.
rem ===========================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo ==========================================================
echo   STEP 2/3  PROBE   (reads 1 cas+dat, read-only, no solve)
echo ==========================================================
echo.

echo.
echo  NOTE  If you CLICK inside this window, Windows console "QuickEdit" mode
echo        FREEZES the whole run until you press Enter or Esc. During the
echo        overnight sweep that can stall it for hours without any sign.
echo        Turn it off: right-click title bar - Properties - untick QuickEdit.
echo        Or simply do not click inside this window while it runs.
echo.
set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY ( py -3 --version >nul 2>&1 && set "PY=py -3" )
if not defined PY ( echo STOP: Python not found. Run run_discover.bat first. & pause & exit /b 1 )

if not exist "work\discovered.json" (
  echo STOP: work\discovered.json is missing.
  echo Run run_discover.bat first -- it works out where the cas/dat live.
  pause
  exit /b 1
)

echo [1/3] generating probe.jou ...
%PY% make_journal.py probe
if errorlevel 1 goto :fail

for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.FLUENT_EXE)"`) do set "FLUENT_EXE=%%A"
for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.FLUENT_DIM)"`) do set "FDIM=%%A"
for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.FLUENT_NPROC)"`) do set "NPROC=%%A"
for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.FLUENT_EXTRA)"`) do set "FEXTRA=%%A"
for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.WORK_DIR)"`) do set "WORKDIR=%%A"

if not exist "%FLUENT_EXE%" (
  echo.
  echo STOP: Fluent not found at "%FLUENT_EXE%"
  echo Check the list in DISCOVERY.md and set FLUENT_EXE in config.py.
  goto :fail
)
echo       Fluent: %FLUENT_EXE%

rem Stale output files make Fluent ask an extra question, and that question
rem EATS THE NEXT JOURNAL LINE. Always start from a clean slate.
if exist "%WORKDIR%\probe_transcript.txt" del /q "%WORKDIR%\probe_transcript.txt"
if exist "%WORKDIR%\probe_*.txt" del /q "%WORKDIR%\probe_*.txt"

echo.
echo [2/3] running Fluent probe -- this reads one case file,
echo       expect a few minutes for a large mesh. Please wait ...
set "JOURNAL=%~dp0probe.jou"
pushd "%WORKDIR%"
type "%JOURNAL%" | "%FLUENT_EXE%" %FDIM% %FEXTRA% -t%NPROC% -wait > probe_run.log 2>&1
popd

findstr /C:"invalid command" "%WORKDIR%\probe_run.log" >nul 2>&1
if not errorlevel 1 (
  echo.
  echo WARNING: the log contains "invalid command" -- some TUI syntax did not
  echo          match on this Fluent version. See TUI_VERIFICATION.md section 3.
  echo          Log: %WORKDIR%\probe_run.log
)

echo.
echo [3/3] summarising into ENVIRONMENT.md ...
%PY% make_journal.py summarize
if errorlevel 1 goto :fail

echo.
echo ==========================================================
echo   Done. Open ENVIRONMENT.md and check the three anchors:
echo     monitor area ~ 0.0025263 m2
echo     V_dy         ~ 0.0274    m3
echo     V_gy         ~ 0.0493    m3
echo   Then run:  run_report.bat
echo ==========================================================
echo.
pause
exit /b 0

:fail
echo.
echo Aborted.
pause
exit /b 1
