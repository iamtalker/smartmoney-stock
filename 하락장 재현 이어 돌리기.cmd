@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 하락장 재현 이어 돌리기
".venv\Scripts\python.exe" "src\smartmoneyesume_bear.py"
