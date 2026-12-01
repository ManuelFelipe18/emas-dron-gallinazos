@echo off
title APAGAR HELICES (parada de emergencia)
cd /d "%~dp0"
call programa\_python.bat || goto :fin
echo Mandando la parada de emergencia: las helices se apagan.
echo (Con el dron sujeto o en el piso. Nunca con el dron volando: se caeria.)
"%VPY%" programa\dron\dron_wifi_cam.py --apagar --registros "%~dp0resultados"
:fin
echo.
pause
