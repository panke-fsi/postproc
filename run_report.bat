@echo off
rem ===========================================================================
rem  STEP 3 of 3 -- EXTRACT + REPORT
rem  Runs Fluent over the selected time steps (read-only, never solves --
rem  SPEC R1), then parses -> CSV -> figures -> audit -> single-file HTML.
rem
rem  ONE FLUENT PROCESS PER TIME STEP. This case has dynamic zones
rem  (fsi_gy / fsi_dy) plus many-to-many mesh interfaces, and re-reading a
rem  case inside one long-lived Fluent session SIGSEGVs on it -- measured:
rem  step 00000 finished cleanly, then the read of the second case died with
rem  "Received signal SIGSEGV". A short-lived process per step has no state
rem  to accumulate, and it also means one bad step cannot kill the rest.
rem
rem  How many steps run is set by RUN_MODE in config.py:
rem    "single" -> 1 step   "smoke" -> 2 steps   "full" -> everything
rem
rem  Run run_discover.bat and run_probe.bat first.
rem  ASCII-only on purpose (cmd decodes .bat with the system ANSI code page).
rem ===========================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo.
echo ==========================================================
echo   STEP 3/3  EXTRACT + REPORT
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

for /f "usebackq delims=" %%A in (`%PY% -c "import config;print(config.FLUENT_EXE)"`) do set "FLUENT_EXE=%%A"
if not exist "%FLUENT_EXE%" (
  echo.
  echo STOP: Fluent not found at "%FLUENT_EXE%"
  echo Check the list in DISCOVERY.md and set FLUENT_EXE in config.py.
  goto :fail
)

rem --- another Fluent session may be a real simulation; never kill it ------
tasklist /fi "imagename eq fluent.exe" 2>nul | find /i "fluent.exe" >nul
if not errorlevel 1 (
  echo NOTICE: fluent.exe is already running on this machine.
  echo   * If that is YOUR SIMULATION: leave it alone. Continuing is safe --
  echo     we only ask the license server for a seat; if none is free this
  echo     script exits cleanly and tells you why.
  echo   * If it is a leftover from a crashed run: end it in Task Manager.
  echo.
)

echo [1/2] Fluent extract -- one short-lived process per time step ...
echo       Progress and ETA are printed step by step below.
echo       Ctrl-C is safe: finished steps are kept, rerunning resumes.
echo.
%PY% run_extract.py %*
if errorlevel 1 goto :extractfail

echo.
echo [2/2] parse + figures + audit + HTML ...
%PY% report.py
if errorlevel 1 goto :assertfail

echo.
echo ==========================================================
echo   Done. Report at output\report_YYYYMMDD_HHMM\report.html
echo ==========================================================
echo.
pause
exit /b 0

:extractfail
echo.
echo ===================================================================
echo  Extraction stopped early. Whatever finished is kept on disk.
echo  Per-step logs: work\logs\step_NNNNN.log  -- the failing step's log
echo  holds the real reason (the console printed a one-line summary).
echo  Rerunning this script resumes: completed steps are skipped.
echo ===================================================================
pause
exit /b 1

:assertfail
echo.
echo ===================================================================
echo  A blocking assertion FAILED. The report was still written, but do
echo  NOT trust it for the paper (SPEC section 7 / R5).
echo  Open the newest output\report_*\report.html and read the audit
echo  table -- it says which check failed and why.
echo ===================================================================
pause
exit /b 1

:fail
echo.
echo Aborted.
pause
exit /b 1
