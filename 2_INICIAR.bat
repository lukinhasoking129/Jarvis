@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto REPAIR
".venv\Scripts\python.exe" -I -B tools\foundation.py doctor
if errorlevel 1 goto REPAIR
echo Iniciando o assistente...
".venv\Scripts\python.exe" -E -s -B assistente.py
if errorlevel 1 (
    echo O assistente encerrou com erro. Nao compartilhe chaves ou dados pessoais.
    exit /b 1
)
exit /b 0
:REPAIR
echo Ambiente ausente ou divergente. Execute 1_INSTALAR.bat para recuperar.
echo O reparo preserva o ambiente anterior e nao altera seus dados.
exit /b 1
