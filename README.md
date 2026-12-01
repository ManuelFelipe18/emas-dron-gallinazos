# EMAS · Disuasión no letal de gallinazos con dron

Proyecto del curso Sistemas Inteligentes 2 (UAM Manizales) para el relleno sanitario EMAS. Una webcam conectada a un PC busca gallinazos negros (*Coragyps atratus*) con un modelo YOLO11s que entrenamos para esa cámara. Cuando confirma uno, un dron KK5 despega, hace un recorrido corto y aterriza solo. El dron no toca al ave: la idea es espantarla con el vuelo.

La explicación completa, con el código y los resultados, está en el [informe (PDF)](docs/Informe_codigo_dron_y_entrenamiento.pdf).

## Resultados

En el conjunto de prueba (1.370 imágenes que el modelo no vio al entrenar), con umbral 0,8, el detector tiene precisión 0,983 y recall 0,814 por imagen: 8 falsas alarmas en 812 imágenes sin gallinazo. Un detector genérico de aves de COCO da 263 en esas mismas imágenes.

Entre el 25 y el 30 de noviembre de 2026 hicimos 44 vuelos bajo techo con el KK5. En 21 aterrizó solo; en los demás se usó la parada de emergencia o la tecla de aterrizar. En esas pruebas se le mostraron a la webcam fotos de gallinazo en un celular: falta probarlo con aves reales en el relleno.

## Estructura

```
programa/                   sistema en uso (Windows)
  detectar_camara.py        webcam + modelo + regla de confirmación -> orden al dron
  dron/dron_wifi_cam.py     protocolo WiFi del KK5 (UDP) y clase Dron
  plataforma.py             servidor local de la plataforma de control
  plataforma_web/           página de la plataforma
  modelos/gallinazo.pt      modelo YOLO11s entrenado
  recorrido.txt             recorrido que hace el dron en cada detección
  ajustes.txt               trim de avance y de lado
entrenamiento/
  preparar_modelo.py        dataset (iNaturalist + COCO) y entrenamiento
  entrenar_colab.ipynb      el mismo script para Google Colab con GPU T4
  metricas/                 resultados en prueba de las versiones v0, v1 y v2
resultados/                 registros de los vuelos y las detecciones (CSV)
docs/                       informe (PDF y Word) y guía de las pruebas con el dron
0_ a 5_*.bat                pasos para ejecutar, en orden
extras/                     pruebas sueltas que usamos para calibrar el dron
```

## Cómo ejecutarlo (Windows)

1. Descargar el repositorio (Code → Download ZIP) y descomprimirlo.
2. `0_INSTALAR_con_internet.bat`, una sola vez y con internet: instala Python si falta y las librerías.
3. `1_PROBAR_CAMARA_sin_dron.bat`: el detector en vivo. Se le muestra a la webcam una foto de gallinazo en el celular y aparece la caja con la confianza.
4. `5_PLATAFORMA_DRON.bat`: la plataforma en el navegador. Sin el dron muestra el historial de los vuelos y el editor de recorridos; con el PC conectado al WiFi del KK5, controla el dron.

Sin la plataforma, el dron se prueba con `2_REVISAR_CONEXION_DRON.bat` y luego `4_PRUEBA_COMPLETA_camara_y_vuelo.bat`. `APAGAR_HELICES.bat` es la parada de emergencia. La guía de [docs/GUIA_PASO_A_PASO.pdf](docs/GUIA_PASO_A_PASO.pdf) explica las pruebas con el dron paso a paso.

## Orden para revisar el código

1. `entrenamiento/preparar_modelo.py`: `autoetiquetar()`, `dividir()`, `entrenar()` y `evaluar_por_imagen()`.
2. `programa/detectar_camara.py`: `bucle()`.
3. `programa/dron/dron_wifi_cam.py`: `paquete_extendido()`, `Dron._enviar()`, `Dron.toque()`, `Dron.aterrizar()` y `Dron.recorrido()`.
4. `programa/plataforma.py`: `Plataforma._camara()`, `_evento_detectado()`, `_aplicar_palancas()` y `crear_manejador()`.

Cada archivo empieza con un resumen de lo que hace, y cada función explica su parte.

## Notas

- Las fotos de las pruebas de vuelo (`resultados/capturas`) no están en el repositorio porque muestran personas. El informe trae recortes sin caras.
- Tampoco están las fotos de prueba del kit, porque no tenemos registradas sus licencias. Para probar la cámara sirve cualquier foto de gallinazo.
- La cámara AMB82-mini que propuso el curso no se pudo adaptar al montaje. El anexo B del informe cuenta qué se hizo con ella.
