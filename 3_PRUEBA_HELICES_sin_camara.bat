@echo off
title Paso 3 - Prueba de helices (el dron NO vuela)
cd /d "%~dp0"
call programa\_python.bat || goto :fin
echo ================================================================
echo   PASO 3 - PRUEBA DE HELICES. Las helices giran 2 s y se apagan.
echo   El dron tiene que estar PEGADO CON CINTA a algo pesado:
echo   el boton de encender es el mismo de despegar y sin cinta se eleva.
echo   Si no se apagan solas: abre APAGAR_HELICES.bat
echo ================================================================
echo.
"%VPY%" programa\dron\dron_wifi_cam.py --helices --helices-s 2 --acelerador 50 --registros "%~dp0resultados"
:fin
echo.
pause
