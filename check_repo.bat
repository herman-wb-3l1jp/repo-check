@echo off
chcp 65001 >nul
cd /d "%~dp0"
"C:\Users\HERMAN\.workbuddy\binaries\python\versions\3.13.12\python.exe" check_repo.py %*
echo.
pause
