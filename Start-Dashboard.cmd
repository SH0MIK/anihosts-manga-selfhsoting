@echo off
setlocal
cd /d "%~dp0"
set "TEMP=D:\Anihosts-Storage\Cache"
set "TMP=%TEMP%"
set "PYTHONDONTWRITEBYTECODE=1"
echo Anihosts dashboard at http://127.0.0.1:8787/
python -B -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/catalog/stats',timeout=3)" >nul 2>&1
if not errorlevel 1 (
  echo Dashboard is already running.
  exit /b 0
)
python -B -u "catalog-pipeline\scripts\dashboard\dashboard.py" --host 127.0.0.1 --port 8787
if errorlevel 1 pause
