@echo off
title Plataforma del dron EMAS
cd /d "%~dp0"
call programa\_python.bat || goto :fin
echo ================================================================
echo   PLATAFORMA DEL DRON EMAS. Se abre sola en el navegador.
echo   Si no se abre, entra a  http://localhost:8765
echo.
echo   Deja esta ventana abierta mientras uses la plataforma.
echo   Para cerrar: Ctrl+C en esta ventana. Si el dron esta en el
echo   aire, primero se le manda aterrizar.
echo   No abras al mismo tiempo el paso 4: los dos usan la webcam.
echo ================================================================
echo.
"%VPY%" programa\plataforma.py --registros "%~dp0resultados"
:fin
echo.
pause
