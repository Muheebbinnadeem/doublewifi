@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 -m doublewifi %*
    goto :end
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
    python -m doublewifi %*
    goto :end
)

echo [DoubleWiFi] Python 3.10+ not found in PATH. Please install Python from https://www.python.org/
pause
exit /b 1

:end
endlocal
