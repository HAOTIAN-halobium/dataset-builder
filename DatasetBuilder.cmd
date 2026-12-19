@echo off
setlocal
set "EXE=%LOCALAPPDATA%\DatasetBuilder\env-public-py311\Scripts\python.exe"
if not exist "%EXE%" (echo Run Install.cmd first. & pause & exit /b 1)
"%EXE%" -I -B "%~dp0main.py" %*
if errorlevel 1 (echo Startup failed. Run install.py --check for diagnostics. & pause & exit /b 1)
