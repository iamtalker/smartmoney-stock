@echo off
chcp 65001 > nul
cd /d "%~dp0프로그램"
if not exist ".venv\Scripts\python.exe" py -m venv .venv
set "PYTHONPATH=src"
".venv\Scripts\python.exe" -c "import pandas, openpyxl" >nul 2>&1
if errorlevel 1 ".venv\Scripts\python.exe" -m pip install -r requirements.txt
".venv\Scripts\python.exe" -m smartmoney.gui_excel
