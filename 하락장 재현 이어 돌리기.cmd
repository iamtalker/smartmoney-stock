@echo off
chcp 65001 >nul
cd /d "%~dp0"
title bear-market rerun
".venv\Scripts\python.exe" "src\smartmoney\resume_bear.py"
