@echo off
setlocal
REM A URL autenticada e criada pelo assistente; nao abrir Electron com URL antiga.
call "%~dp02_INICIAR.bat" %*
exit /b %errorlevel%
