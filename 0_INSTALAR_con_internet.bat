@echo off
title Paso 0 - Instalacion (con internet)
cd /d "%~dp0"
echo ================================================================
echo   PASO 0 - INSTALACION. Necesita internet. Tarda de 5 a 15 min.
echo ================================================================
echo.
set "VENV=%USERPROFILE%\emas_dron_venv"
set "VPY="

rem En el PC de Manuel ya existe el entorno del proyecto: si tiene lo necesario, se reutiliza.
set "VIEJO=%USERPROFILE%\gallinazos_venv\Scripts\python.exe"
if exist "%VIEJO%" (
  "%VIEJO%" -c "import ultralytics, cv2, serial" >nul 2>&1
  if not errorlevel 1 set "VPY=%VIEJO%"
)
if defined VPY goto :preparar

set "PY="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python --version >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto :sin_python

echo Python encontrado:
%PY% --version
if not exist "%VENV%\Scripts\python.exe" (
  echo Creando el entorno en %VENV% ...
  %PY% -m venv "%VENV%"
)
set "VPY=%VENV%\Scripts\python.exe"
if not exist "%VPY%" goto :error
echo.
echo Instalando paquetes (ultralytics, opencv, pyserial). Puede tardar varios minutos...
"%VPY%" -m pip install --upgrade pip
"%VPY%" -m pip install -r programa\requirements.txt
if errorlevel 1 goto :error

:preparar
>"programa\python_ruta.txt" echo %VPY%
echo.
echo Probando el modelo con las fotos de prueba y buscando la webcam...
"%VPY%" programa\preparar_sin_internet.py
echo.
echo Si arriba dice INSTALACION LISTA, sigue con 1_PROBAR_CAMARA_sin_dron.bat
goto :fin

:sin_python
echo No encontre Python en este PC. Lo voy a instalar con winget (Python 3.12)...
winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
echo.
echo  CIERRA esta ventana y vuelve a abrir 0_INSTALAR_con_internet.bat
echo  Si winget fallo: instala Python 3.12 desde https://www.python.org/downloads/
echo  marcando la casilla "Add python.exe to PATH", y vuelve a abrir este archivo.
goto :fin

:error
echo.
echo  ERROR en la instalacion. Revisa que haya internet y vuelve a abrir este archivo.
echo  Si se repite, toma una foto de esta ventana y mandala a Manuel.

:fin
echo.
pause
