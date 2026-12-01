@echo off
title Vuelo - despegue aunque el dron no conteste
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo VUELO LIBRE: el dron despega de verdad. Solo con espacio despejado y si Manuel lo pide.
echo Despegue de prueba sin exigir respuesta del dron.
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --despegue --arriba 2 --forzar --registros "%~dp0..\resultados"
:fin
echo.
pause
