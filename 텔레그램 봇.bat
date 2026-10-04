@echo off
chcp 65001 >nul
cd /d "%~dp0프로그램"
title telegram-bot
".venv\Scripts\python.exe" -W ignore "src\smartmoney	elegram_bot.py"
pause
