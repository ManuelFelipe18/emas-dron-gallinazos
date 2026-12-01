@echo off
REM Entrenamiento local del detector. NO hace falta para la demostracion: el modelo ya esta en
REM programa\modelos\gallinazo.pt. El modelo en uso se entreno en Google Colab (entrenar_colab.ipynb)
REM porque en la CPU de un portatil 3 epocas tomaron 2,5 horas; este .bat sirve en un PC con GPU NVIDIA.
REM Instala dependencias, descarga el dataset (mas de 1 GB) y entrena. Si se corta, se vuelve a abrir y
REM retoma desde la ultima etapa terminada. El modelo nuevo queda en entrenamiento\modelos\.
cd /d "%~dp0"
set "VENV=%USERPROFILE%\gallinazos_venv"
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY (python --version >nul 2>&1 && set "PY=python")
if not defined PY (
  echo No encontre Python. Instalalo con:  winget install -e --id Python.Python.3.12
  echo o desde python.org marcando "Add python.exe to PATH". Luego vuelve a abrir este archivo.
  pause
  exit /b 1
)
if not exist "%VENV%\Scripts\python.exe" %PY% -m venv "%VENV%"
set "VPY=%VENV%\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip
nvidia-smi >nul 2>&1 && "%VPY%" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
"%VPY%" -m pip install ultralytics pyserial
"%VPY%" preparar_modelo.py %*
pause
