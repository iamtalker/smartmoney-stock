@echo off
chcp 65001 >nul
cd /d "%~dp0프로그램"
title data-collect
".venv\Scripts\python.exe" -W ignore "src\smartmoney\collect_data.py"
timeout /t 20
