@echo off
chcp 65001 >nul
cd /d "%~dp0프로그램"
title telegram-bot
".venv\Scripts\python.exe" -W ignore "src\smartmoney\telegram_bot.py"
pause
