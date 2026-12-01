@echo off
title Helices - prueba completa (camara + helices, dron pegado)
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
set "CAM=0"
if exist "programa\camara.txt" set /p CAM=<"programa\camara.txt"
echo ================================================================
echo   PASO 4 - PRUEBA COMPLETA. Cuando la camara confirme un gallinazo,
echo   las helices giran 2 s y se apagan. Una sola vez por prueba.
echo   El dron sigue PEGADO CON CINTA, igual que en el paso 3.
echo   Para cerrar: clic sobre la ventana de video y tecla q
echo   (no cierres con la X: con q las helices se apagan antes de salir).
echo ================================================================
echo.
"%VPY%" programa\detectar_camara.py --fuente %CAM% --dron --dron-modo helices --dron-helices-s 2 --dron-acelerador 50 --max-vuelos 1 --registros "%~dp0..\resultados"
:fin
echo.
pause
