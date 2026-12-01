@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
py -3.14 -I -B -X utf8 "%~dp0install.py"
if not errorlevel 1 exit /b 0
echo Setup did not finish. Check Python 3.14 x64, Tcl/Tk, pip and Korean OCR in README.md.
pause
exit /b 1
