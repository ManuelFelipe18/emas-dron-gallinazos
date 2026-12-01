@echo off
title Vuelo - corregir la deriva del dron
cd /d "%~dp0.."
call programa\_python.bat || goto :fin
echo Despues de un vuelo libre, dile hacia donde se fue el dron y el proximo vuelo lo compensa.
echo.
"%VPY%" programa\ajustar_deriva.py
:fin
echo.
pause
