@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Execute primeiro 1_INSTALAR.bat.
    exit /b 1
)
echo Executando regressoes selecionadas. Use --ui para incluir a interface.
".venv\Scripts\python.exe" -B tools\run_regression_tests.py %*
exit /b %errorlevel%
