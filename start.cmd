@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0AFK-Zen.exe" (
  echo AFK-Zen.exe is missing. Extract the entire ZIP before starting.
  pause
  exit /b 1
)
start "" "%~dp0AFK-Zen.exe" gui
