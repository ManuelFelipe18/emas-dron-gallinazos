@echo off
title Vuelo - despegue con paquetes de 20 bytes
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo VUELO LIBRE: el dron despega de verdad. Solo con espacio despejado y si Manuel lo pide.
echo Despegue de prueba usando el formato largo (20 bytes).
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --despegue --arriba 2 --formato largo --registros "%~dp0..\resultados"
:fin
echo.
pause
