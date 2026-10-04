@echo off
chcp 65001 > nul
cd /d "%~dp0프로그램"
if not exist ".venv\Scripts\python.exe" py -m venv .venv
call ".venv\Scripts\activate.bat"
python -c "import pandas, openpyxl" >nul 2>&1
if errorlevel 1 python -m pip install -r requirements.txt
set "PYTHONPATH=src"
python -m smartmoney.gui_excel
