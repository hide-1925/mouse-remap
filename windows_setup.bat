@echo off
rem mouse-remap: install the required Python libraries and open the settings window.
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py
echo Installing required libraries (hidapi, pynput)...
%PY% -m pip install --user -r requirements.txt
if errorlevel 1 (
  echo.
  echo [ERROR] Library installation failed. Check that Python is installed
  echo         and that pip can reach the internet ^(proxy settings^).
  pause
  exit /b 1
)
echo.
echo Done. Opening the settings window...
start "" "%~dp0mouse_remap_settings.pyw"
