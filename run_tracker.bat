@echo off
cd /d C:\malv\Email-Chatbot
if not exist logs mkdir logs
set PYTHONUTF8=1
echo ===== %date% %time% ===== >> logs\tracker.log
.venv\Scripts\python.exe -m tracker.run --days 7 >> logs\tracker.log 2>&1