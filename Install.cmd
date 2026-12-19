@echo off
@where py >nul 2>nul
if errorlevel 1 (echo Install Python 3.11 x64 with the Windows launcher. & pause & exit /b 1)
py -3.11 -I -B "%~dp0install.py" %*
if errorlevel 1 (pause & exit /b 1)
pause
