@echo off
setlocal
cd /d "%~dp0electron_build"
where npm.cmd >nul 2>&1
if errorlevel 1 (
    echo Instale Node.js LTS com npm: https://nodejs.org/
    exit /b 1
)
REM npm ci pode substituir node_modules, que contem apenas dependencias geradas.
REM Bloqueia scripts gerais; executa somente o instalador Electron explicito.
call npm.cmd ci --ignore-scripts --no-audit --no-fund
if errorlevel 1 exit /b 1
node node_modules\electron\install.js
if errorlevel 1 exit /b 1
if not exist "node_modules\electron\dist\electron.exe" exit /b 1
echo Runtime Electron instalado a partir de package-lock.json. Abra 2_INICIAR.bat.
exit /b 0
