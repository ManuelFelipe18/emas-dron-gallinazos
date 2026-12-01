@echo off
title Paso 2 - Revisar la conexion con el dron (NO despega)
cd /d "%~dp0"
call programa\_python.bat || goto :fin
echo ================================================================
echo   PASO 2 - REVISAR LA CONEXION. El dron NO va a despegar.
echo   El PC debe estar conectado a la red WiFi del dron.
echo ================================================================
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --verificar --registros "%~dp0resultados"
:fin
echo.
pause
