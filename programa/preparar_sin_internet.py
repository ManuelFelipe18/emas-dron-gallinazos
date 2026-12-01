"""Último paso de la instalación (con internet): deja todo listo para trabajar conectado al WiFi del dron.

Carga el modelo, lo prueba con las fotos de fotos_de_prueba (así Ultralytics baja ahora la fuente que usa
para dibujar las cajas, que sin internet no podría bajar) y lista las cámaras que abren.
"""
from __future__ import annotations

import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
FOTOS = AQUI.parent / "fotos_de_prueba"

print(f"Python {sys.version.split()[0]}")
try:
    import cv2
    import ultralytics
    from ultralytics import YOLO
except ImportError as e:
    raise SystemExit(f"FALTA UN PAQUETE ({e}). Vuelve a abrir 0_INSTALAR_con_internet.bat con internet.")
print(f"OpenCV {cv2.__version__} | Ultralytics {ultralytics.__version__}")

modelo = YOLO(str(AQUI / "modelos" / "gallinazo.pt"))
fallas = 0
for foto in sorted(FOTOS.glob("*.jpg")):
    r = modelo.predict(str(foto), conf=0.5, imgsz=640, verbose=False)[0]
    r.plot()  # fuerza la descarga de la fuente de las etiquetas ahora que hay internet
    confs = ", ".join(f"{c:.2f}" for c in r.boxes.conf.tolist()) or "-"
    if foto.stem.startswith("sin_"):  # foto sin gallinazo: solo informa, no frena la instalación
        nota = "OK" if len(r.boxes) == 0 else "detecta algo (avisale a Manuel, puedes seguir)"
    else:
        nota = "OK" if len(r.boxes) > 0 else "REVISAR"
        fallas += len(r.boxes) == 0
    print(f"  {foto.name:32s} gallinazos: {len(r.boxes):2d}  confianza: {confs:28s} {nota}")

camaras = []
for i in range(4):
    cap = cv2.VideoCapture(i, cv2.CAP_DSHOW) if sys.platform == "win32" else cv2.VideoCapture(i)
    if cap.isOpened() and cap.read()[0]:
        camaras.append(i)
    cap.release()
print(f"Camaras que abren: {camaras or 'NINGUNA (conecta la webcam y repite)'}")

if fallas == 0 and camaras:
    print("\n==================  INSTALACION LISTA  ==================")
else:
    print("\nLa instalacion termino, pero hay algo que revisar (mira las lineas de arriba).")
