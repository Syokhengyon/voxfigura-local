@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 1. 合成服务（VoxFigura 内核，127.0.0.1:8766）
start "voxfigura-synth" /min "D:\Program Files\Anaconda\python.exe" "%~dp0server.py"
rem 2. 原项目页服务（127.0.0.1:8981，derive.html）
start "ipatts-web" /min /d "D:\兴趣爱好\NewIPATTS\NewIPATTS-main" cmd /c "node tools\serve.mjs"
timeout /t 3 >nul
start "" "http://127.0.0.1:8981/"
