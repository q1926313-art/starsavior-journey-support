@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "ENV_DIR=%~dp0.journey-venv"
if not exist "%ENV_DIR%\Scripts\python.exe" goto setup
"%SystemRoot%\System32\fc.exe" /b "%~dp0requirements.txt" "%ENV_DIR%\installed-requirements.txt" >nul 2>&1
if errorlevel 1 goto setup
"%ENV_DIR%\Scripts\python.exe" -E -s -B -X utf8 "%~dp0sub-tools\journey\support\journey_live_panel.py" %*
if not errorlevel 1 exit /b 0
echo The panel could not run. See the error above and README.md.
pause
exit /b 1
:setup
echo Setup is missing, incomplete, or out of date. Run install.cmd in this folder first.
pause
exit /b 1
