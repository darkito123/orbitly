@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\activate.bat" (
  echo The .venv folder was not found in this folder.
  pause
  exit /b 1
)
call ".venv\Scripts\activate.bat"
echo === Installing requirements ===
pip install -r requirements.txt
echo === Running tests ===
python -m pytest
echo === Starting Orbitly at http://localhost:8000 ===
uvicorn orbitly.main:app --reload
pause
