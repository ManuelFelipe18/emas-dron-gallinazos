@echo off
title Vuelo - despegue subiendo mas
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo VUELO LIBRE: el dron despega de verdad. Solo con espacio despejado y si Manuel lo pide.
echo Despegue de prueba con 0,7 s extra de palanca de altura arriba.
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --despegue --arriba 2 --subir 0.7 --registros "%~dp0..\resultados"
:fin
echo.
pause
