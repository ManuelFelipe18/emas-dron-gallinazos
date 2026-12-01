@echo off
rem Busca el Python que dejo listo 0_INSTALAR_con_internet.bat y lo guarda en la variable VPY.
set "VPY="
if exist "%~dp0python_ruta.txt" set /p VPY=<"%~dp0python_ruta.txt"
if defined VPY if exist "%VPY%" exit /b 0
rem Si falta python_ruta.txt (por ejemplo al copiar la carpeta), se buscan los entornos conocidos.
set "VPY=%USERPROFILE%\emas_dron_venv\Scripts\python.exe"
if exist "%VPY%" exit /b 0
set "VPY=%USERPROFILE%\gallinazos_venv\Scripts\python.exe"
if exist "%VPY%" exit /b 0
set "VPY="
echo.
echo  Falta la instalacion. Primero abre 0_INSTALAR_con_internet.bat (con internet).
echo.
exit /b 1
