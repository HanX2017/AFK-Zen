@echo off
setlocal
cd /d "%~dp0"
if not exist ".build-env\Scripts\python.exe" (
  py -3.11 -m venv .build-env
  if errorlevel 1 goto failed
)
".build-env\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto failed
".build-env\Scripts\python.exe" tools\build_portable.py
if errorlevel 1 goto failed
echo Build completed. See dist\.
pause
exit /b 0
:failed
echo Build failed. Developers need Python 3.11 x64 and an internet connection.
pause
exit /b 1
