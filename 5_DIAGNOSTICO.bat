@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -I -B tools\foundation.py doctor --smoke
    exit /b
)
echo Ambiente ausente. Execute 1_INSTALAR.bat.
exit /b 1
