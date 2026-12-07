@echo off
rem Show connected mice and their button names, then wait.
cd /d "%~dp0"
set PY=python
where py >nul 2>nul && set PY=py
%PY% -m mouse_remap list
pause
