@echo off
rem Starts SupportGuard on port 8001 with Orbitly's manual, for the "Report a problem" link.
rem Needs: the supportguard folder next to the orbitly folder, and SUPPORTGUARD_SECRET in backend\.env.
rem Close the window (or press Ctrl+C) to stop it.
setlocal
set "ORBITLY=%~dp0.."
set "SG=%ORBITLY%\..\supportguard"
if not exist "%SG%\app\main.py" (
  echo Cannot find the supportguard folder next to orbitly: %SG%
  pause
  exit /b 1
)
set "WEBHOOK_SECRET="
for /f "usebackq tokens=1* delims==" %%a in ("%ORBITLY%\backend\.env") do (
  if /i "%%a"=="SUPPORTGUARD_SECRET" set "WEBHOOK_SECRET=%%b"
  if /i "%%a"=="SUPPORTGUARD_MODEL" set "SUPPORTGUARD_MODEL=%%b"
)
if "%WEBHOOK_SECRET%"=="" (
  echo SUPPORTGUARD_SECRET is missing in backend\.env. Add a line like SUPPORTGUARD_SECRET=some-long-random-text
  pause
  exit /b 1
)
set "SUPPORTGUARD_KB_DIR=%ORBITLY%\support\kb"
cd /d "%SG%"
if not exist supportguard.db .venv\Scripts\python scripts\seed_db.py
echo.
if defined SUPPORTGUARD_MODEL (echo Language model: %SUPPORTGUARD_MODEL%) else (echo No language model: rules and search only)
echo SupportGuard is running with the Orbitly manual on http://localhost:8001
echo.
.venv\Scripts\python -m uvicorn app.main:app --port 8001
