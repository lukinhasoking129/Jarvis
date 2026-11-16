@echo off
setlocal
cd /d "%~dp0"
echo As dependencias de voz fazem parte do lock completo.
echo Modelos, drivers, permissoes do microfone e contas continuam separados.
call "%~dp01_INSTALAR.bat" %*
exit /b %errorlevel%
