@echo off
cd /d C:\malv\Email-Chatbot
if not exist logs mkdir logs
set PYTHONUTF8=1
echo ===== %date% %time% ===== >> logs\summary.log
.venv\Scripts\python.exe -m tracker.weekly_summary >> logs\summary.log 2>&1