@echo off
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /R /C:":8766 .*LISTENING" /C:":8981 .*LISTENING"') do taskkill /PID %%p /F >nul 2>nul
echo stopped
