@echo off
setlocal
cd /d "%~dp0"
set "LUZ_PY=%LOCALAPPDATA%\LuzDeRua\venv\Scripts\python.exe"
if not exist "%LUZ_PY%" (
    py -3 -m venv "%LOCALAPPDATA%\LuzDeRua\venv"
    if errorlevel 1 goto :falha
)
"%LUZ_PY%" -m pip --disable-pip-version-check install -q -r requirements.txt
if errorlevel 1 goto :falha
echo.
echo Abra http://127.0.0.1:8000 no navegador. Para encerrar, pressione Ctrl+C.
echo.
"%LUZ_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
if errorlevel 1 goto :falha
exit /b 0
:falha
echo Confira as mensagens acima. Este projeto requer Python 3.11 ou posterior.
pause
exit /b 1
