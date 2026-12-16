@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\activate.bat" (
  echo The .venv folder was not found in this folder.
  pause
  exit /b 1
)
call ".venv\Scripts\activate.bat"
rem Demo mode: invented data, its own database file (demo.db), no real sign-in.
set ORBITLY_DEMO=1
set ORBITLY_DB=demo.db
set ORBITLY_BASE_URL=http://localhost:8010
rem The demo talks to its own SupportGuard (port 8011, own database), started here in a second window.
set SUPPORTGUARD_URL=http://localhost:8011
set SUPPORTGUARD_SECRET=orbitly-demo-only-secret
start "SupportGuard for the demo" cmd /k "%~dp0..\support\start_supportguard_demo.bat"
echo === Starting the Orbitly DEMO at http://localhost:8010 ===
uvicorn orbitly.main:app --port 8010
pause
