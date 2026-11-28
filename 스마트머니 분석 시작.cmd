@echo off
chcp 65001 > nul
cd /d "%~dp0프로그램"
if errorlevel 1 goto CD_FAIL

if exist ".venv\Scripts\python.exe" goto CHECK_EXISTING
if not exist ".venv" goto SELECT_314
echo 기존 가상환경을 사용할 수 없어 삭제하고 다시 만듭니다.
rmdir /s /q ".venv"
if exist ".venv" goto REMOVE_FAIL
goto SELECT_314

:CHECK_EXISTING
".venv\Scripts\python.exe" -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto ENV_READY
echo 기존 가상환경이 실행되지 않거나 지원되지 않아 삭제하고 다시 만듭니다.
rmdir /s /q ".venv"
if exist ".venv" goto REMOVE_FAIL
goto SELECT_314

:SELECT_314
py -3.14 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_314

:SELECT_313
py -3.13 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_313

:SELECT_312
py -3.12 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_312

:SELECT_311
py -3.11 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_311

:SELECT_310
py -3.10 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_310

:SELECT_PY
py -3 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_PY

:SELECT_PATH
python -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_PATH

:SELECT_LOCAL_314
"%LocalAppData%\Programs\Python\Python314\python.exe" -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_LOCAL_314

:SELECT_PROGRAMFILES_314
"%ProgramFiles%\Python314\python.exe" -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_PROGRAMFILES_314

:INSTALL_PYTHON
where winget >nul 2>&1
if errorlevel 1 goto PYTHON_GUIDE
echo 지원되는 Python이 없어 Python 3.14 (64비트)를 설치합니다. 처음에 약관 동의를 물으면 읽고 답하세요.
call winget install --id Python.Python.3.14 -e --source winget --scope user --architecture x64
"%LocalAppData%\Programs\Python\Python314\python.exe" -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_LOCAL_314
py -3.14 -c "import sys,sysconfig; raise SystemExit(0 if sys.version_info >= (3,10) and sys.version_info < (3,15) and sysconfig.get_platform() == 'win-amd64' else 1)" >nul 2>&1
if not errorlevel 1 goto CREATE_314
goto INSTALL_PYTHON_NOT_FOUND

:PYTHON_GUIDE
echo Python 3.14 (64비트)를 python.org에서 설치하세요. 3.15 이상과 32비트는 아직 지원하지 않습니다.
echo 설치된 Python 목록:
py -0p
pause
exit /b 1

:INSTALL_PYTHON_NOT_FOUND
echo 설치를 마쳤다면 이 파일을 다시 실행하세요.
goto PYTHON_GUIDE

:CREATE_LOCAL_314
"%LocalAppData%\Programs\Python\Python314\python.exe" -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_PROGRAMFILES_314
"%ProgramFiles%\Python314\python.exe" -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY
:CREATE_314
py -3.14 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_313
py -3.13 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_312
py -3.12 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_311
py -3.11 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_310
py -3.10 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_PY
py -3 -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:CREATE_PATH
python -m venv .venv
if errorlevel 1 goto VENV_FAIL
goto ENV_READY

:ENV_READY
set "PYTHONPATH=src"
".venv\Scripts\python.exe" -c "import pandas, openpyxl" >nul 2>&1
if errorlevel 1 goto INSTALL_REQUIREMENTS
goto RUN_PROGRAM

:INSTALL_REQUIREMENTS
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto PIP_FAIL
".venv\Scripts\python.exe" -c "import pandas, openpyxl" >nul 2>&1
if errorlevel 1 goto IMPORT_FAIL

:RUN_PROGRAM
".venv\Scripts\python.exe" -m smartmoney.gui_excel
if errorlevel 1 goto PROGRAM_FAIL
exit /b 0

:CD_FAIL
echo 프로그램 폴더로 이동하지 못했습니다. 파일 위치와 폴더 이름을 확인하세요.
pause
exit /b 1

:REMOVE_FAIL
echo 기존 프로그램\.venv 폴더를 삭제하지 못했습니다.
pause
exit /b 1

:VENV_FAIL
echo 가상환경을 만들지 못했습니다. Python 설치와 권한을 확인하세요.
pause
exit /b 1

:PIP_FAIL
echo 필요한 패키지를 설치하지 못했습니다. 인터넷 연결과 설치 오류를 확인하세요.
pause
exit /b 1

:IMPORT_FAIL
echo pandas 또는 openpyxl을 불러오지 못했습니다.
pause
exit /b 1

:PROGRAM_FAIL
echo 프로그램 실행 중 오류가 발생했습니다.
pause
exit /b 1
