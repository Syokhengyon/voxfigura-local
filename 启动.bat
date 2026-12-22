@echo off
setlocal
cd /d "%~dp0"
set "PYW=D:\Program Files\Anaconda\pythonw.exe"
if not exist "%PYW%" set "PYW=D:\Program Files\Anaconda\python.exe"
if not exist "%PYW%" set "PYW=pythonw"
start "" "%PYW%" "%~dp0desktop.py"
endlocal
