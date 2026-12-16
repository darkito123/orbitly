@echo off
rem Starts a SEPARATE SupportGuard for the Orbitly demo, on port 8011, with its own database file.
rem What demo visitors write never reaches your real SupportGuard (port 8001) and is never mixed with it.
rem The secret below is only for the demo and protects nothing real.
setlocal
set "ORBITLY=%~dp0.."
set "SG=%ORBITLY%\..\supportguard"
if not exist "%SG%\app\main.py" (
  echo Cannot find the supportguard folder next to orbitly: %SG%
  pause
  exit /b 1
)
set "WEBHOOK_SECRET=orbitly-demo-only-secret"
set "SUPPORTGUARD_DB=demo-supportguard.db"
set "SUPPORTGUARD_KB_DIR=%ORBITLY%\support\kb"
set "SUPPORTGUARD_MODEL="
rem Use the same local language model as the real SupportGuard (SUPPORTGUARD_MODEL in backend\.env), so the demo writes real drafts.
if exist "%ORBITLY%\backend\.env" for /f "usebackq tokens=1* delims==" %%a in ("%ORBITLY%\backend\.env") do (
  if /i "%%a"=="SUPPORTGUARD_MODEL" set "SUPPORTGUARD_MODEL=%%b"
)
cd /d "%SG%"
if not exist demo-supportguard.db .venv\Scripts\python scripts\seed_db.py demo-supportguard.db
if defined SUPPORTGUARD_MODEL (echo Language model: %SUPPORTGUARD_MODEL%) else (echo No language model: rules and search only, so the drafts are plain)
echo SupportGuard for the demo is running on http://localhost:8011
.venv\Scripts\python -m uvicorn app.main:app --port 8011
