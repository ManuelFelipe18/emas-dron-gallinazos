@echo off
title Paso 1 - Prueba de la camara (sin dron)
cd /d "%~dp0"
call programa\_python.bat || goto :fin
echo ================================================================
echo   PASO 1 - PRUEBA DE LA CAMARA. El dron no participa.
echo ================================================================
echo  Que camara uso?   0 = la del portatil    1 = una camara USB
set "CAM=0"
set /p "CAM=  Escribe 0 o 1 y presiona Enter (solo Enter = 0): "
>"programa\camara.txt" echo %CAM%
echo.
echo  Se abre una ventana con el video (tarda unos segundos).
echo  Muestrale a la camara una foto de gallinazo desde el celular.
echo  Para cerrar: clic sobre la ventana de video y tecla q
echo.
"%VPY%" programa\detectar_camara.py --fuente %CAM% --registros "%~dp0resultados"
:fin
echo.
pause
