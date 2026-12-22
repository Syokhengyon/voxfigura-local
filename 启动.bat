@echo off
setlocal
cd /d "%~dp0"
set "PY=D:\Program Files\Anaconda\python.exe"
if not exist "%PY%" set "PY=python"
netstat -ano | findstr /R /C:":8766 .*LISTENING" >nul 2>nul
if errorlevel 1 start "" /min "%PY%" "%~dp0server.py" --no-browser
powershell -NoProfile -Command "for ($i=0; $i -lt 60; $i++) { try { Invoke-WebRequest -Uri 'http://127.0.0.1:8766/health' -UseBasicParsing -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep -Milliseconds 500 } }"
start "" "http://127.0.0.1:8766/"
endlocal
