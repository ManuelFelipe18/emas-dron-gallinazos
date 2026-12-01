@echo off
title Vuelo - prueba completa aunque el dron no conteste
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
set "CAM=0"
if exist "programa\camara.txt" set /p CAM=<"programa\camara.txt"
echo VUELO LIBRE: el dron despega de verdad. Solo con espacio despejado y si Manuel lo pide.
echo Prueba completa sin exigir respuesta del dron.
echo.
"%VPY%" programa\detectar_camara.py --fuente %CAM% --dron --dron-forzar --dron-arriba 2 --max-vuelos 1 --registros "%~dp0..\resultados"
:fin
echo.
pause
