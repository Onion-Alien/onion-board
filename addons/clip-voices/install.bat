@echo off
rem Fallback installer: Onion Board's Voice tab has a Get button that does the same.
rem Needs Python 3.12+ (python.org). About 820 MB with the voice model.
rem   install.bat --quiet   no "press a key" at the end
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
if not exist .venv\Scripts\python.exe (
  %PY% -m venv .venv || goto :fail
)
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt || goto :fail
.venv\Scripts\python.exe helper.py --download || goto :fail
.venv\Scripts\python.exe helper.py --self-test
echo.
echo Voice from a clip is installed. Press Refresh in Onion Board's Voice tab.
if /i not "%~1"=="--quiet" pause
exit /b 0
:fail
echo.
echo Install failed - see the messages above.
if /i not "%~1"=="--quiet" pause
exit /b 1
