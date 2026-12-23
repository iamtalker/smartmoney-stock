@echo off
chcp 65001 > nul
cd /d "%~dp0프로그램"
if errorlevel 1 goto FAIL
if not exist ".venv\Scripts\python.exe" goto FIRST
set "PYTHONPATH=src"
".venv\Scripts\python.exe" -m smartmoney.buffett_note
if errorlevel 1 goto FAIL
exit /b 0

:FIRST
echo 먼저 "스마트머니 분석 시작.cmd"를 한 번 실행해 설치를 마치세요.
pause
exit /b 1

:FAIL
echo 버핏 노트를 열지 못했습니다. 위에 나온 오류를 확인하세요.
pause
exit /b 1
