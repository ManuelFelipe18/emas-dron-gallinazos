@echo off
title Vuelo - EMERGENCIA aterrizar
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo USALO SOLO CON EL DRON EN EL AIRE: en el piso lo haria despegar.
echo Si la prueba con camara sigue abierta, usa mejor la tecla a en la ventana de video.
echo Mandando el aterrizaje automatico...
"%VPY%" programa\dron\dron_wifi_cam.py --aterrizar --registros "%~dp0..\resultados"
:fin
echo.
pause
