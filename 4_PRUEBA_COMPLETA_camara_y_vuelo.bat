@echo off
title Paso 4 - Prueba completa (camara + recorrido)
cd /d "%~dp0"
call programa\_python.bat || goto :fin
set "CAM=0"
if exist "programa\camara.txt" set /p CAM=<"programa\camara.txt"
echo ================================================================
echo   PASO 4 - PRUEBA COMPLETA CON RECORRIDO. Cuando la camara confirme un
echo   gallinazo, el dron despega, hace el recorrido de programa\recorrido.txt
echo   y aterriza solo. Lo repite cada vez que detecte un gallinazo, sin
echo   cerrar el programa (con 5 s de pausa despues de cada aterrizaje).
echo   El dron va SIN cinta. Espacio despejado, nadie a menos de 2 m.
echo.
echo   Teclas en la ventana de video:
echo     a = si sigue en el aire 3 s despues de ATERRIZAR, otro toque
echo     e = apagar motores de golpe (solo si esta bajito o fuera de control)
echo     q = cerrar
echo ================================================================
echo.
"%VPY%" programa\detectar_camara.py --fuente %CAM% --dron --dron-modo recorrido --dron-toque 10 --max-vuelos 0 --registros "%~dp0resultados"
:fin
echo.
pause
