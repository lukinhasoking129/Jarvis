@echo off
setlocal
cd /d "%~dp0"
echo Instalacao reproduzivel do assistente / CPython 3.14 x64
set "PY_CMD="
py -3.14 -I -c "import sys,struct; assert sys.version_info[:2]==(3,14) and struct.calcsize('P')==8" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.14"
if defined PY_CMD goto INSTALL
python -I -c "import sys,struct; assert sys.version_info[:2]==(3,14) and struct.calcsize('P')==8" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto INSTALL
echo Instale CPython 3.14 x64 com Tcl/Tk e Python Launcher:
echo https://www.python.org/downloads/windows/
exit /b 1
:INSTALL
%PY_CMD% -I -B tools\foundation.py install %*
if errorlevel 1 exit /b 1
echo.
echo Python pronto. Voz e OAuth incluidos; modelos e contas nao sao baixados/configurados.
echo Para a janela Central nativa, execute 6_INSTALAR_DESKTOP.bat uma vez.
echo Depois execute 2_INICIAR.bat. Diagnostico: 5_DIAGNOSTICO.bat
exit /b 0
