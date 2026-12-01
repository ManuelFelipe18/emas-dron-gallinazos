@echo off
title Vuelo - recorrido sin camara
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo VUELO LIBRE: el dron despega de verdad. Solo con espacio despejado y si Manuel lo pide.
echo El recorrido del paso 4 sin camara: despega, hace programa\recorrido.txt y aterriza.
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --recorrido --toque 10 --registros "%~dp0..\resultados"
:fin
echo.
pause
