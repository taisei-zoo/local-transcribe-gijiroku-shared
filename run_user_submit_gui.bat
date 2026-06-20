@echo off
setlocal

cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

python "user_submit_gui.py"

set "EXITCODE=%ERRORLEVEL%"
endlocal & exit /b %EXITCODE%
