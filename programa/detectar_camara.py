"""Detección de gallinazos con la cámara del PC y disparo del dron (pasos 1 y 4 del kit).

Qué pasa con cada cuadro de la webcam:
  1. El modelo que entrenamos (modelos/gallinazo.pt, un YOLO11s; ver entrenamiento/preparar_modelo.py) busca
     gallinazos con confianza mínima 0,8.
  2. Regla de confirmación: gallinazo en al menos 3 de los últimos 5 cuadros y 5 s desde el evento anterior.
     Un falso positivo en un solo cuadro no alcanza a disparar nada.
  3. Cada gallinazo confirmado deja una captura y una fila en resultados/eventos_AAAA-MM-DD.csv y, con --dron,
     lanza el recorrido en un hilo aparte para que el video no se congele mientras el dron vuela.
  4. Después de cada vuelo hay una pausa (--dron-pausa, 5 s) antes de aceptar otro despegue.

Uso:  python detectar_camara.py [--fuente 0] [--conf 0.8] [--dron] [--dron-modo recorrido] [--max-vuelos 1]
Teclas (con la ventana de video seleccionada): q = salir, s = guardar captura, n = guardar negativo, a = otro
toque de aterrizar (modo vuelo), e = parada de emergencia (apaga motores).

La plataforma (plataforma.py) usa el mismo modelo y reutiliza abrir_fuente y abrir_registro de este archivo.
"""
from __future__ import annotations

import argparse
import csv
import os
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
from ultralytics import YOLO

AQUI = Path(__file__).resolve().parent
MODELO = AQUI / "modelos" / "gallinazo.pt"
COCO_AVE = 14  # clase 'bird' del YOLO genérico de COCO; solo se usa si falta gallinazo.pt
# Opcional (sprint 1): una ESP32 por USB que prende un LED mientras dura la señal. El kit actual no la usa.
# VID USB de los puentes serie que traen las placas ESP32: CP210x, CH340, FTDI y USB nativo de Espressif.
VID_ESP32 = {0x10C4, 0x1A86, 0x0403, 0x303A}


def abrir_registro(carpeta: Path):
    """CSV de eventos: una fila por gallinazo confirmado (hora, cuántos, confianza máxima, cajas, FPS, captura y
    qué hizo el dron).
    """
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta = carpeta / f"eventos_{datetime.now():%Y-%m-%d}.csv"
    nuevo = not ruta.exists()
    f = ruta.open("a", newline="", encoding="utf-8")
    escritor = csv.writer(f)
    if nuevo:
        escritor.writerow(["fecha_hora", "n_gallinazos", "conf_max", "cajas_xyxy", "fps", "captura", "dron"])
    return f, escritor


def abrir_fuente(fuente: str):
    """Abre la webcam (si la fuente es un número) o un video o stream. Devuelve None si no abre."""
    if not fuente.isdigit():
        cap = cv2.VideoCapture(fuente)
        return cap if cap.isOpened() else None
    # En Windows el backend por defecto (MSMF) falla con muchas webcams USB; DirectShow sí las abre.
    backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF] if os.name == "nt" else [cv2.CAP_ANY]
    for backend in backends:
        cap = cv2.VideoCapture(int(fuente), backend)
        if cap.isOpened() and cap.read()[0]:
            return cap
        cap.release()
    return None


def abrir_esp32(puerto: str):
    """Abre el puerto serie de la ESP32 del LED (opcional); con 'auto' la busca por su VID USB."""
    import serial  # pyserial
    from serial.tools import list_ports

    if puerto == "auto":
        candidatos = [p.device for p in list_ports.comports() if p.vid in VID_ESP32]
        if not candidatos:
            print("No encontré la ESP32 por USB: la cámara sigue, pero sin LED.")
            return None
        puerto = candidatos[0]
    conexion = serial.Serial(puerto, 115200, timeout=0)
    time.sleep(2)  # al abrir el puerto la ESP32 se reinicia; se espera a que arranque
    print(f"ESP32 conectada en {puerto}")
    return conexion


def franja(vista, y: int, texto: str, fondo: tuple[int, int, int]) -> None:
    """Barra de color con texto encima del video (señal, estado del dron, pausa)."""
    cv2.rectangle(vista, (0, y), (vista.shape[1], y + 34), fondo, -1)
    cv2.putText(vista, texto, (10, y + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)


def main() -> None:
    """Prepara el modelo, el dron (con --dron) y la cámara; el trabajo cuadro a cuadro está en bucle()."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--fuente", default="0", help="índice de webcam (0, 1...), archivo de video o URL rtsp/http")
    ap.add_argument("--modelo", default=str(MODELO))
    ap.add_argument("--conf", type=float, default=0.8, help="0.8: precision 0.98 y recall 0.81 por imagen en test (modelo v2)")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--confirmar", type=int, default=3, help="cuadros con detección, de los últimos 5, para disparar")
    ap.add_argument("--espera", type=float, default=5.0, help="segundos mínimos entre dos eventos")
    ap.add_argument("--registros", default=str(AQUI / "registros"), help="carpeta para eventos, capturas y vuelos")
    ap.add_argument("--dron", action="store_true",
                    help="acciona el dron WiFi_CAM (KK5) en cada evento; el PC debe estar en el WiFi del dron")
    ap.add_argument("--dron-modo", choices=["vuelo", "recorrido", "helices"], default="vuelo",
                    help="vuelo: despega y aterriza; recorrido: despega, hace recorrido.txt y aterriza; "
                         "helices: enciende las hélices y las apaga (dron sujeto)")
    ap.add_argument("--dron-recorrido", default=None, help="archivo de tramos (sin dar: programa/recorrido.txt)")
    ap.add_argument("--dron-helices-s", type=float, default=2.0, help="segundos con las hélices encendidas")
    ap.add_argument("--dron-toque", type=int, default=None,
                    help="paquetes del toque de aterrizar (25 por segundo); sin dar: el de dron_wifi_cam.py")
    ap.add_argument("--dron-acelerador", type=int, default=None,
                    help="palanca de altura en modo hélices: 0 abajo, 128 centro, 255 arriba")
    ap.add_argument("--dron-formato", choices=["auto", "corto", "largo"], default="auto",
                    help="auto: lo dice el dron al conectar (tipo 1 = 8 bytes, tipo 2 = 20 bytes)")
    ap.add_argument("--dron-extendido", action="store_true", help="igual que --dron-formato largo")
    ap.add_argument("--dron-ip", default="192.168.4.153", help="IP del dron; 127.0.0.1 para el simulador")
    ap.add_argument("--dron-arriba", type=float, default=1.0, help="segundos en el aire antes de bajar")
    ap.add_argument("--dron-subir", type=float, default=0.0, help="segundos extra con la palanca de altura arriba")
    ap.add_argument("--dron-trim-roll", type=int, default=None, help="trim de roll (+ derecha); sin dar: el de ajustes.txt")
    ap.add_argument("--dron-trim-pitch", type=int, default=None, help="trim de pitch (+ adelante); sin dar: el de ajustes.txt")
    ap.add_argument("--max-vuelos", type=int, default=0, help="vuelos por sesión (0 = sin límite)")
    ap.add_argument("--dron-pausa", type=float, default=5.0,
                    help="segundos de pausa después de cada vuelo antes de aceptar otro despegue")
    ap.add_argument("--dron-forzar", action="store_true", help="manda el despegue aunque el dron no esté contestando")
    ap.add_argument("--serial", help="puerto de la ESP32 (COM5) o 'auto': envía '1' al empezar la señal y '0' al terminar")
    args = ap.parse_args()

    if Path(args.modelo).exists():
        modelo, clases, etiqueta = YOLO(args.modelo), None, "gallinazo"
    else:
        # Sin modelo entrenado todavía: detector COCO de aves genérico para no quedarse sin demo.
        print(f"No existe {args.modelo}; uso YOLO11n-COCO clase 'bird' (detecta cualquier ave).")
        modelo, clases, etiqueta = YOLO("yolo11n.pt"), [COCO_AVE], "ave (generico)"

    registros = Path(args.registros)
    puerto = abrir_esp32(args.serial) if args.serial else None
    dron, tramos = None, None
    if args.dron:
        from dron.dron_wifi_cam import MOVIMIENTOS, RECORRIDO, Dron, leer_recorrido  # dron/dron_wifi_cam.py

        # El recorrido se lee antes de abrir la cámara: si tiene un error, se sabe de una vez y no en pleno vuelo.
        if args.dron_modo == "recorrido":
            try:
                tramos = leer_recorrido(args.dron_recorrido or RECORRIDO)
            except (OSError, ValueError) as e:
                raise SystemExit(f"No pude leer el recorrido: {e}")
            print("Recorrido: " + ", ".join(f"{m} {s:g} s" + (f" ({f})" if MOVIMIENTOS[m][0] else "")
                                            for m, s, f in tramos))

        formato = "largo" if args.dron_extendido else args.dron_formato
        extendido = {"auto": None, "corto": False, "largo": True}[formato]
        print(f"Conectando con el dron {args.dron_ip}...")
        extra = {"toque": args.dron_toque} if args.dron_toque else {}
        dron = Dron(args.dron_ip, extendido, args.dron_trim_roll, args.dron_trim_pitch, registro=registros, **extra)
        time.sleep(0.5)
        print(dron.estado())
        if args.dron_modo != "helices":
            print("Teclas en la ventana de video: a = otro toque de aterrizar (si sigue en el aire), "
                  "e = apagar motores (cae)")

    cap = abrir_fuente(args.fuente)
    if cap is None:
        disponibles = [i for i in range(5) if abrir_fuente(str(i)) is not None]
        if dron:
            dron.cerrar()
        raise SystemExit(f"No pude abrir la fuente {args.fuente}. Cámaras que sí abren: {disponibles or 'ninguna'}")

    capturas = registros / "capturas"
    capturas.mkdir(parents=True, exist_ok=True)
    negativos = registros / "negativos"
    negativos.mkdir(exist_ok=True)
    archivo, registro = abrir_registro(registros)
    helices = args.dron_modo == "helices"
    args.tramos = tramos
    try:
        bucle(args, cap, modelo, clases, etiqueta, dron, puerto, capturas, negativos, registro, archivo, helices)
    except KeyboardInterrupt:
        print("\nInterrumpido con Ctrl+C")
    finally:
        # Pase lo que pase (q, Ctrl+C o un error), el dron se detiene antes de cerrar.
        if puerto:
            puerto.write(b"0\n")
            puerto.close()
        if dron:
            dron.cerrar()  # apaga las hélices o manda aterrizar si hace falta
        cap.release()
        archivo.close()
        cv2.destroyAllWindows()


def bucle(args, cap, modelo, clases, etiqueta, dron, puerto, capturas, negativos, registro, archivo, helices) -> None:
    """Un cuadro por vuelta: detecta, aplica la regla de confirmación, lanza el vuelo y dibuja. Sale con q."""
    # ventana: si hubo gallinazo (True/False) en cada uno de los últimos 5 cuadros.
    ventana, ultimo_evento, senal_hasta, led, vuelos = deque(maxlen=5), 0.0, 0.0, False, 0
    fin_vuelo, estaba_volando = 0.0, False
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t0 = time.perf_counter()
        # Inferencia YOLO sobre el cuadro: r.boxes trae las cajas con confianza >= --conf.
        r = modelo.predict(frame, conf=args.conf, classes=clases, imgsz=args.imgsz, verbose=False)[0]
        fps = 1 / (time.perf_counter() - t0)
        n = len(r.boxes)
        ventana.append(n > 0)
        vista = r.plot()
        # El vuelo corre en un hilo llamado "vuelo": mientras exista, el dron está ocupado.
        volando = any(t.name == "vuelo" for t in threading.enumerate())
        cupo = not args.max_vuelos or vuelos < args.max_vuelos  # --max-vuelos 0 = sin límite
        if estaba_volando and not volando:
            fin_vuelo = time.time()  # la pausa cuenta desde que terminó el vuelo (aterrizaje incluido)
        estaba_volando = volando
        resta_pausa = fin_vuelo + args.dron_pausa - time.time()

        # Evita disparos por un falso positivo aislado: exige detección sostenida y un tiempo muerto.
        ahora = time.time()
        if sum(ventana) >= args.confirmar and ahora - ultimo_evento >= args.espera:
            ultimo_evento, senal_hasta = ahora, ahora + 2
            captura = capturas / f"{datetime.now():%Y%m%d_%H%M%S}.jpg"
            cv2.imwrite(str(captura), vista)
            # El vuelo corre aparte para no congelar el video; un evento durante el vuelo no lanza otro.
            accion = "sin dron"
            if dron and not dron.responde() and not args.dron_forzar:
                accion = "dron sin respuesta"
                print(f"{datetime.now():%H:%M:%S}  Gallinazo confirmado, pero el dron no contesta: no se manda despegar")
            elif dron and not volando and cupo and resta_pausa <= 0:
                vuelos += 1
                if helices:
                    accion = f"helices {vuelos}"
                    print(f"{datetime.now():%H:%M:%S}  GALLINAZO CONFIRMADO -> encender helices {vuelos}")
                    objetivo, parametros = dron.prueba_helices, (args.dron_helices_s, args.dron_acelerador)
                else:
                    accion = f"despegue {vuelos}"
                    print(f"{datetime.now():%H:%M:%S}  GALLINAZO CONFIRMADO -> orden de despegue {vuelos}")
                    if args.tramos:
                        objetivo, parametros = dron.recorrido, (args.tramos,)
                    else:
                        objetivo, parametros = dron.vuelo, (args.dron_arriba, args.dron_subir)
                threading.Thread(target=objetivo, args=parametros, name="vuelo", daemon=True).start()
            elif dron:
                accion = "en vuelo" if volando else ("pausa" if resta_pausa > 0 else "limite de vuelos")
            # Cada confirmación queda en el CSV aunque el dron no despegue; la columna "dron" dice por qué (pausa, en
            # vuelo, sin respuesta...).
            registro.writerow([
                datetime.now().isoformat(timespec="milliseconds"), n,
                round(float(r.boxes.conf.max()), 3) if n else 0,
                [[round(v) for v in caja] for caja in r.boxes.xyxy.tolist()],
                round(fps, 1), captura.name, accion,
            ])
            archivo.flush()
            if os.name == "nt":
                import winsound
                winsound.Beep(1500, 200)

        # Señal de 2 s en pantalla (y en el LED de la ESP32, si está conectada) después de cada confirmación.
        senal = ahora < senal_hasta
        if puerto and senal != led:
            puerto.write(b"1\n" if senal else b"0\n")
            led = senal
        if senal:
            franja(vista, 0, "SENAL: DESPEGAR DRON", (0, 0, 255))
        if dron:
            if volando:
                texto = "HELICES ENCENDIDAS" if helices else ("DRON EN RECORRIDO" if args.tramos else "DRON EN VUELO")
                franja(vista, 34, f"{texto} (vuelo {vuelos})", (0, 140, 255))
            elif resta_pausa > 0:
                franja(vista, 34, f"Pausa: siguiente vuelo disponible en {resta_pausa:.0f} s", (90, 90, 90))
            elif not cupo:
                hecho = "Prueba de helices hecha" if helices else "Vuelo de prueba hecho"
                franja(vista, 34, f"{hecho}. Cierra con la tecla q", (90, 90, 90))
            else:
                texto = dron.estado() + (f"  |  vuelos: {vuelos}" if vuelos else "")
                franja(vista, 34, texto, (0, 150, 0) if dron.responde() else (0, 0, 200))
        cv2.putText(vista, f"{etiqueta}: {n}  |  {fps:.1f} FPS", (10, vista.shape[0] - 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
        if dron:
            ayuda = "e = apagar motores" if helices else "a = aterrizar otra vez  |  e = apagar motores (cae)"
            for color, grosor in (((0, 0, 0), 4), ((255, 255, 255), 1)):
                cv2.putText(vista, ayuda, (10, vista.shape[0] - 45), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, grosor)
        cv2.imshow("EMAS - deteccion de gallinazos (q para salir)", vista)

        tecla = cv2.waitKey(1) & 0xFF
        if tecla == ord("q"):
            break
        # Tecla a: otro toque de aterrizar, por si el dron sigue en el aire después del aterrizaje automático.
        # El botón de aterrizar es el mismo de despegar y alterna: dos toques seguidos lo harían subir otra vez,
        # por eso se exigen 3 s desde el último toque.
        if dron and tecla == ord("a") and not helices:
            espera = dron.ultimo_toque + 3.0 - time.time()  # cuenta también el toque automático y el despegue
            if espera > 0:
                print(f"{datetime.now():%H:%M:%S}  Tecla a ignorada: espera {espera:.1f} s mas (dos toques seguidos lo harian subir)")
            else:
                dron.ultimo_toque = time.time()
                print(f"{datetime.now():%H:%M:%S}  Tecla a: otro toque de aterrizar")
                threading.Thread(target=dron.aterrizar, args=("aterrizar_manual", True), daemon=True).start()
        if dron and tecla == ord("e"):
            print(f"{datetime.now():%H:%M:%S}  Tecla e: parada de emergencia, los motores se apagan")
            threading.Thread(target=dron.apagar, args=("apagar_manual",), daemon=True).start()
        if tecla == ord("s"):
            cv2.imwrite(str(capturas / f"manual_{datetime.now():%Y%m%d_%H%M%S}.jpg"), vista)
        if tecla == ord("n"):  # frame sin gallinazo (limpio, sin cajas) para reentrenar como negativo
            cv2.imwrite(str(negativos / f"{datetime.now():%Y%m%d_%H%M%S_%f}.jpg"), frame)
            print(f"Negativo guardado ({len(list(negativos.glob('*.jpg')))} en total)")


if __name__ == "__main__":
    main()
