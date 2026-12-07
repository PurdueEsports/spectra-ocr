@echo off
rem Double-click to open the Spectra OCR operator panel. Runs setup the first time.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto start
echo Spectra OCR is not set up yet. Running setup first...
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% spectra.py setup
if errorlevel 1 goto failed
:start
".venv\Scripts\python.exe" spectra.py start %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo Spectra OCR stopped with an error. Read the messages above.
pause
exit /b 1
