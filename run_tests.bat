@echo off
setlocal
cd /d "%~dp0"
set "PRZERYWNIK_PYTHON=%~dp0.runtime\venv-py3148\Scripts\python.exe"
if not exist "%PRZERYWNIK_PYTHON%" (
  echo Brak srodowiska projektu. Przygotuj je wedlug README.md.
  exit /b 1
)
"%PRZERYWNIK_PYTHON%" -B -S "%~dp0scripts\run_tests.py" %*
exit /b %errorlevel%
