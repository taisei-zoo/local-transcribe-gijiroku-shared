@echo off
setlocal

cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
)

python "shared_folder_queue_worker.py"

set "EXITCODE=%ERRORLEVEL%"
endlocal & exit /b %EXITCODE%
