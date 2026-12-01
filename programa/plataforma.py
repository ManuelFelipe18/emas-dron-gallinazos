"""Plataforma de control del dron KK5 (proyecto EMAS). Se abre con 5_PLATAFORMA_DRON.bat.

Es un servidor web local (solo responde en este PC, en http://localhost:8765) más una página que se abre en el
navegador. No necesita internet: funciona con el PC conectado al WiFi del dron. Solo usa la librería estándar de
Python y lo que ya instaló el kit (ultralytics y opencv, para la cámara).

Cómo está armado:
  - Plataforma (clase): todo el estado. Tiene el objeto Dron de dron/dron_wifi_cam.py, la cámara con el
    detector (mismo modelo y misma regla de 3 de 5 cuadros que detectar_camara.py), los contadores y el
    historial, que se arma con los CSV de la carpeta resultados.
  - Manejador HTTP (crear_manejador): cada botón de la página es un POST /api/... que llama a un método de
    Plataforma. La página pide GET /api/estado cada 0,4 s para redibujarse. /video y /video_dron mandan el
    video como MJPEG (una imagen JPEG tras otra).
  - plataforma_web/index.html: la página. Solo dibuja y llama a la API; la lógica de vuelo está aquí y en
    dron_wifi_cam.py.

Hilos que corren a la vez: el del servidor (uno por petición), el supervisor (20 veces por segundo), el de la
cámara, los dos del Dron (enviar y recibir) y el del vuelo en curso.

Uso:  python plataforma.py [--puerto 8765] [--registros ..\\resultados] [--no-abrir]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
from dron.dron_wifi_cam import (AJUSTES, IP_DRON, MOVIMIENTOS, NEUTRO, PAQUETES_TOQUE, RECORRIDO,  # noqa: E402
                                Dron, leer_ajustes, leer_recorrido)

# Archivos: la página, la configuración que se cambia en Ajustes y la biblioteca de recorridos.
WEB = AQUI / "plataforma_web" / "index.html"
CONFIG = AQUI / "plataforma.json"
BIBLIOTECA = AQUI / "recorridos"
MANUAL_TIMEOUT = 0.35  # si el navegador deja de mandar palancas (tecla suelta, pestaña cerrada), vuelven al trim
SEPARACION_TOQUES = 3.0  # despegar y aterrizar son el mismo botón: dos toques seguidos lo harían subir otra vez

# Valores por defecto de la pestaña Ajustes; lo que se cambie allá queda en plataforma.json.
CONFIG_INICIAL = {
    "ip": IP_DRON, "camara": 0, "conf": 0.8, "imgsz": 640, "confirmar": 3, "espera": 5.0, "pausa": 5.0,
    "toque": PAQUETES_TOQUE, "fuerza_manual": 50,
    # Calibración de la vista previa (velocidad con fuerza 100). Solo sirve para dibujar el trayecto estimado.
    "vel_avance": 1.5, "vel_lado": 1.2, "vel_giro": 120.0, "vel_altura": 0.5,
    "espacio": 3.0,  # radio en metros del espacio libre alrededor de la base (aviso en el editor)
    "sonido": True,  # pitido en el navegador cuando se confirma un gallinazo
}

# Encabezado que se escribe arriba de cada recorrido guardado, para quien lo abra con el Bloc de notas.
AYUDA_RECORRIDO = """# RECORRIDO que hace el dron cada vez que la camara confirma un gallinazo.
# Lo escribe la plataforma (5_PLATAFORMA_DRON); tambien se puede editar a mano con el Bloc de notas.
#
# Una linea por tramo:   movimiento   segundos   fuerza
#   movimiento: adelante, atras, izquierda, derecha, subir, bajar, quieto,
#               girar_izquierda, girar_derecha  (gira sobre si mismo)
#   segundos:   cuanto dura el tramo (de 0 a 10)
#   fuerza:     cuanto se corre la palanca, de 0 a 100 (100 = al tope). "quieto" no la usa.
# La fuerza se suma al trim de ajustes.txt, que es lo que lo mantiene quieto.
"""

# Recorridos con los que arranca la biblioteca. Ninguno usa "atras": con trim_pitch -93 la palanca de avance ya está
# casi al fondo y hacia atrás solo quedan 35 pasos.
PREDEFINIDOS = {
    "ida_y_vuelta_girando": [("quieto", 3.0, 0), ("adelante", 3.0, 70), ("quieto", 2.0, 0),
                             ("girar_izquierda", 2.0, 80), ("quieto", 2.0, 0), ("adelante", 3.0, 70),
                             ("quieto", 2.0, 0), ("girar_izquierda", 2.0, 80), ("quieto", 2.0, 0)],
    "cuadrado_girando": [("quieto", 3.0, 0)] + [t for _ in range(4) for t in (
        ("adelante", 3.0, 70), ("quieto", 1.5, 0), ("girar_izquierda", 1.0, 80), ("quieto", 1.0, 0))],
    "barrido_lateral": [("quieto", 3.0, 0), ("izquierda", 1.5, 60), ("quieto", 1.5, 0), ("derecha", 3.0, 60),
                        ("quieto", 1.5, 0), ("izquierda", 1.5, 60), ("quieto", 2.0, 0)],
    "vigilancia_giro": [("quieto", 3.0, 0), ("girar_derecha", 4.0, 70), ("quieto", 2.0, 0)],
}


def ahora_txt() -> str:
    return datetime.now().strftime("%H:%M:%S")


def limitar(valor: float, minimo: float = 0, maximo: float = 255) -> int:
    """Redondea y deja el valor dentro del rango de una palanca (0-255 por defecto)."""
    return int(max(minimo, min(maximo, round(valor))))


def validar_tramos(datos) -> list[tuple[str, float, int]]:
    """Revisa los tramos que manda la página (JSON) con las mismas reglas que leer_recorrido."""
    if not isinstance(datos, list) or not datos:
        raise ValueError("el recorrido no tiene tramos")
    if len(datos) > 60:
        raise ValueError("máximo 60 tramos")
    tramos = []
    for n, t in enumerate(datos, 1):
        mov = str(t.get("movimiento", "")).lower()
        if mov not in MOVIMIENTOS:
            raise ValueError(f"tramo {n}: movimiento '{mov}' no existe")
        seg = float(t.get("segundos", 0))
        fuerza = 0 if mov == "quieto" else int(t.get("fuerza", 0))
        if not 0 < seg <= 10 or not 0 <= fuerza <= 100:
            raise ValueError(f"tramo {n}: los segundos van de 0 a 10 y la fuerza de 0 a 100")
        tramos.append((mov, round(seg, 2), fuerza))
    return tramos


def escribir_recorrido(ruta: Path, tramos, titulo: str = "") -> None:
    """Guarda un recorrido en el formato de recorrido.txt, con el encabezado de ayuda."""
    lineas = [AYUDA_RECORRIDO.rstrip("\n")]
    if titulo:
        lineas.append(f"# Recorrido: {titulo}")
    lineas.append("")
    for mov, seg, fuerza in tramos:
        lineas.append((f"{mov:<16} {seg:<5g}" + (f" {fuerza}" if mov != "quieto" else "")).rstrip())
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")


def tramos_json(tramos) -> list[dict]:
    return [{"movimiento": m, "segundos": s, "fuerza": f} for m, s, f in tramos]


def nombre_valido(nombre: str) -> str:
    """Nombre de archivo seguro para la biblioteca: minúsculas, números, _ y -; máximo 40 caracteres."""
    limpio = re.sub(r"[^a-z0-9_\-]+", "_", nombre.strip().lower()).strip("_")
    if not limpio:
        raise ValueError("ponle un nombre al recorrido (letras, números o _)")
    return limpio[:40]


# Estado de la plataforma: todo lo que la página muestra o controla pasa por esta clase.
class Plataforma:
    def __init__(self, registros: Path):
        self.registros = registros
        self.config = dict(CONFIG_INICIAL)
        # camara.txt lo escribe el paso 1 (qué webcam usar); plataforma.json guarda lo que se cambie en Ajustes.
        camara_txt = AQUI / "camara.txt"
        if camara_txt.exists() and camara_txt.read_text().strip().isdigit():
            self.config["camara"] = int(camara_txt.read_text().strip())
        if CONFIG.exists():
            try:
                self.config.update(json.loads(CONFIG.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        self.dron: Dron | None = None
        self.conectando = False
        self.error_dron = ""
        self.recorrido_vuelo: list = []  # tramos del vuelo en curso, para la vista en vivo
        self.manual = {"roll": 0, "pitch": 0, "throttle": 0, "yaw": 0}  # última orden manual (-100 a 100)
        self.manual_t = 0.0
        self.log: deque = deque(maxlen=60)
        self.candado = threading.Lock()
        # cámara
        self.cam_activa = self.cam_cargando = False
        self.cam_error = ""
        self.cam_jpeg: bytes | None = None
        self.cam_id = 0
        self.cam_fps = 0.0
        self.cam_n = 0
        self.cam_conf = 0.0
        self.auto = False
        self.senal_hasta = 0.0
        self.vuelos_auto = 0
        self.fin_vuelo = 0.0
        self._estaba_volando = False
        self.aire_sesion = 0.0  # segundos en el aire desde que se abrió la plataforma (para cuidar la batería)
        self.ses_detecciones = 0  # gallinazos confirmados desde que se abrió la plataforma
        self.ses_recorridos = 0   # recorridos lanzados desde que se abrió la plataforma
        # Caché de los CSV de resultados (se releen como mucho cada 2 s).
        self._cache: dict = {}
        self._cache_t = 0.0
        # Para medir el enlace: paquetes enviados y de video por segundo.
        self._enlace = (time.time(), 0, 0)
        self.enlace = {"tx": 0.0, "video": 0.0}
        self.sembrar_biblioteca()
        threading.Thread(target=self._supervisor, daemon=True).start()

    # Utilidades.
    def anotar_log(self, texto: str, tipo: str = "info") -> None:
        self.log.append({"hora": ahora_txt(), "texto": texto, "tipo": tipo})
        print(f"{ahora_txt()}  {texto}")

    def guardar_config(self) -> None:
        CONFIG.write_text(json.dumps(self.config, indent=2, ensure_ascii=False), encoding="utf-8")

    def sembrar_biblioteca(self) -> None:
        """La primera vez crea la biblioteca con los recorridos predefinidos y una copia del recorrido actual."""
        if BIBLIOTECA.exists() and any(BIBLIOTECA.glob("*.txt")):
            return
        for nombre, tramos in PREDEFINIDOS.items():
            escribir_recorrido(BIBLIOTECA / f"{nombre}.txt", tramos, nombre)
        try:
            escribir_recorrido(BIBLIOTECA / "mi_recorrido.txt", leer_recorrido(RECORRIDO), "mi_recorrido")
        except (OSError, ValueError):
            pass

    def dron_listo(self) -> Dron:
        """El dron conectado, o un error claro para la página."""
        d = self.dron
        if not d or not d.activo:
            raise ValueError("el dron no está conectado")
        return d

    # Dron: conexión, supervisor y órdenes de vuelo.
    def conectar(self, ip: str) -> None:
        """Conecta en un hilo aparte: Dron() puede tardar hasta 3 s esperando el tipo de cámara y la página no debe
        congelarse.
        """
        if self.conectando:
            raise ValueError("ya se está conectando")
        if self.dron and self.dron.en_aire:
            raise ValueError("el dron está en el aire: aterrízalo antes de reconectar")
        self.config["ip"] = ip
        self.guardar_config()
        self.conectando, self.error_dron = True, ""

        def tarea():
            try:
                if self.dron:
                    self.dron.cerrar()
                self.anotar_log(f"Conectando con el dron {ip}...")
                self.dron = Dron(ip, None, registro=self.registros, toque=int(self.config["toque"]))
                if self.dron.responde():
                    self.anotar_log(f"Dron conectado: tipo {self.dron.tipo}, paquetes de {self.dron.formato()}", "ok")
                else:
                    self.anotar_log("El dron no contestó. Revisa que el PC esté en el WiFi del dron.", "error")
            except OSError as e:
                self.error_dron = str(e)
                self.anotar_log(f"No pude abrir la conexión: {e}", "error")
            finally:
                self.conectando = False
        threading.Thread(target=tarea, daemon=True).start()

    def desconectar(self) -> None:
        d = self.dron
        if d:
            if d.en_aire:
                raise ValueError("el dron está en el aire: aterrízalo antes de desconectar")
            d.cerrar()
            self.dron = None
            self.anotar_log("Dron desconectado")

    def _supervisor(self) -> None:
        """Hilo que corre 20 veces por segundo mientras la plataforma está abierta.

        Aplica las palancas del control manual (o el trim en reposo), suma el tiempo en el aire de la sesión,
        mide el enlace (paquetes por segundo) y anota cuándo terminó el último vuelo, para la pausa del modo
        automático.
        """
        antes = time.time()
        while True:
            d = self.dron
            ahora = time.time()
            if d and d.activo and (d.en_aire or d.volando):
                self.aire_sesion += ahora - antes
            antes = ahora
            if d and d.activo:
                t0, tx0, v0 = self._enlace
                if ahora - t0 >= 1.0:
                    self.enlace = {"tx": round((d.tx - tx0) / (ahora - t0), 1),
                                   "video": round((d.rx_video - v0) / (ahora - t0), 1)}
                    self._enlace = (ahora, d.tx, d.rx_video)
                if self._estaba_volando and not d.volando:
                    self.fin_vuelo = time.time()
                self._estaba_volando = d.volando
                self._aplicar_palancas(d)
            time.sleep(0.05)

    def _aplicar_palancas(self, d: Dron) -> None:
        """Control manual con hombre muerto.

        La página manda las teclas presionadas cada 100 ms; si deja de llegar orden durante 0,35 s (tecla
        suelta, pestaña cerrada, WiFi caído), las palancas vuelven al trim.
        """
        if d.volando:  # durante un recorrido mandan los tramos
            return
        base_r, base_p = NEUTRO + d.trim_roll, NEUTRO + d.trim_pitch
        # Sin exigir en_aire: si el aterrizaje automático falla, el dron sigue arriba y hay que poder moverlo.
        m = self.manual if time.time() - self.manual_t < MANUAL_TIMEOUT else None
        if m:
            # Igual que en los recorridos: de -100 a 100 por 1,27 = hasta 127 pasos desde la base.
            d.roll = limitar(base_r + m["roll"] * 1.27)
            d.pitch = limitar(base_p + m["pitch"] * 1.27)
            d.throttle = limitar(NEUTRO + m["throttle"] * 1.27)
            d.yaw = limitar(NEUTRO + m["yaw"] * 1.27)
        else:
            d.roll, d.pitch, d.throttle, d.yaw = base_r, base_p, NEUTRO, NEUTRO

    def poner_trim(self, pitch: int, roll: int) -> None:
        """Guarda el trim en ajustes.txt (lo leen todos los programas) y lo aplica al dron conectado."""
        pitch, roll = limitar(pitch, -120, 120), limitar(roll, -120, 120)
        AJUSTES.write_text(f"trim_pitch={pitch}\ntrim_roll={roll}\n", encoding="utf-8")
        if self.dron:
            # En reposo lo aplica el supervisor; si va en un recorrido, se nota desde el siguiente vuelo.
            self.dron.trim_pitch, self.dron.trim_roll = pitch, roll
        self.anotar_log(f"Trim guardado: avance {pitch:+d}, lado {roll:+d}", "ok")

    def puede_tocar(self, d: Dron) -> None:
        """Despegar y aterrizar son el mismo botón: se exigen 3 s entre toques para que el dron no los tome como
        dos órdenes.
        """
        espera = d.ultimo_toque + SEPARACION_TOQUES - time.time()
        if espera > 0:
            raise ValueError(f"espera {espera:.1f} s: dos toques seguidos lo harían subir otra vez")

    def lanzar_recorrido(self, tramos, origen: str) -> None:
        """Despega y hace un recorrido en el hilo "vuelo" (botón Volar, editor o modo automático).

        Antes revisa que el dron esté conectado, contestando, en tierra y con 3 s desde el último toque.
        """
        d = self.dron_listo()
        with self.candado:
            if d.volando or d.en_aire:
                raise ValueError("el dron ya está volando")
            if not d.responde():
                raise ValueError("el dron no está contestando")
            self.puede_tocar(d)
            self.manual_t = 0.0
            d.roll, d.pitch = NEUTRO + d.trim_roll, NEUTRO + d.trim_pitch
            d.throttle = d.yaw = NEUTRO
            self.recorrido_vuelo = tramos_json(tramos)
            self.ses_recorridos += 1
            d.volando = True  # que el supervisor no toque las palancas mientras arranca el hilo
            threading.Thread(target=d.recorrido, args=(tramos,), name="vuelo", daemon=True).start()
        self.anotar_log(f"DESPEGUE ({origen}): recorrido de {len(tramos)} tramos", "vuelo")

    def despegar_manual(self) -> None:
        """Despega sin recorrido: el dron queda en el aire y se maneja con el teclado (control manual)."""
        d = self.dron_listo()
        with self.candado:
            if d.volando or d.en_aire:
                raise ValueError("el dron ya está en el aire")
            if not d.responde():
                raise ValueError("el dron no está contestando")
            self.puede_tocar(d)
            d.anotar("despegar", "manual (plataforma)")
            d.en_aire = True
            threading.Thread(target=d.toque, args=(0x01,), daemon=True).start()
        self.anotar_log("DESPEGUE manual: muévelo con el teclado (control manual)", "vuelo")

    def aterrizar(self) -> None:
        """Toque de aterrizaje automático (botón Aterrizar o tecla L)."""
        d = self.dron_listo()
        self.puede_tocar(d)
        self.manual_t = 0.0
        d.ultimo_toque = time.time()
        threading.Thread(target=d.aterrizar, args=("aterrizar_manual", True), daemon=True).start()
        self.anotar_log("ATERRIZAR: toque de aterrizaje automático", "vuelo")

    def emergencia(self) -> None:
        """Parada de emergencia: motores apagados al instante (botón rojo o barra espaciadora)."""
        d = self.dron_listo()
        self.manual_t = 0.0
        threading.Thread(target=d.apagar, args=("apagar_manual",), daemon=True).start()
        self.anotar_log("PARADA DE EMERGENCIA: motores apagados", "error")

    def palancas(self, datos: dict) -> None:
        """Orden del control manual que manda la página: roll, pitch, throttle y yaw de -100 a 100."""
        self.manual = {k: limitar(float(datos.get(k, 0)), -100, 100) for k in ("roll", "pitch", "throttle", "yaw")}
        self.manual_t = time.time()
        if self.dron and self.dron.activo:
            self._aplicar_palancas(self.dron)  # sin esperar la siguiente vuelta del supervisor

    # Cámara con el detector.
    def encender_camara(self, indice: int) -> None:
        """Enciende la webcam con el detector en un hilo aparte (cargar el modelo toma unos segundos)."""
        if self.cam_activa or self.cam_cargando:
            raise ValueError("la cámara ya está encendida")
        self.cam_activa = self.cam_cargando = True
        self.cam_error = ""
        threading.Thread(target=self._camara, args=(indice,), daemon=True).start()

    def apagar_camara(self) -> None:
        """Apaga la cámara; el modo automático se apaga con ella."""
        self.cam_activa = False
        self.auto = False

    def _camara(self, indice: int) -> None:
        """Hilo de la cámara: el mismo ciclo de detectar_camara.py, pero sin ventana.

        Cada cuadro pasa por el modelo, se aplica la regla de 3 de los últimos 5 cuadros con 5 s entre eventos,
        y el cuadro con las cajas dibujadas queda como JPEG en cam_jpeg para el video de la página.
        """
        try:
            import cv2
            from ultralytics import YOLO

            from detectar_camara import COCO_AVE, MODELO, abrir_fuente, abrir_registro
        except ImportError as e:
            self.cam_error = f"falta un paquete ({e}); abre 0_INSTALAR_con_internet"
            self.cam_activa = self.cam_cargando = False
            return
        self.anotar_log(f"Encendiendo la cámara {indice} y cargando el detector...")
        # Nuestro modelo; si faltara, el detector genérico de aves de COCO, para no quedarse sin demostración.
        if MODELO.exists():
            modelo, clases = YOLO(str(MODELO)), None
        else:
            modelo, clases = YOLO("yolo11n.pt"), [COCO_AVE]
        cap = abrir_fuente(str(indice))
        if cap is None:
            self.cam_error = f"no pude abrir la cámara {indice} (¿la está usando otro programa?)"
            self.anotar_log(self.cam_error, "error")
            self.cam_activa = self.cam_cargando = False
            return
        self.config["camara"] = indice  # se recuerda solo si abrió bien
        self.guardar_config()
        capturas = self.registros / "capturas"
        capturas.mkdir(parents=True, exist_ok=True)
        archivo, registro = abrir_registro(self.registros)
        ventana, ultimo_evento = deque(maxlen=5), 0.0
        self.cam_cargando = False
        self.anotar_log("Cámara encendida", "ok")
        try:
            while self.cam_activa:
                ok, frame = cap.read()
                if not ok:
                    self.cam_error = "la cámara dejó de mandar imagen"
                    break
                t0 = time.perf_counter()
                r = modelo.predict(frame, conf=float(self.config["conf"]), classes=clases,
                                   imgsz=int(self.config["imgsz"]), verbose=False)[0]
                self.cam_fps = 1 / max(1e-6, time.perf_counter() - t0)
                n = len(r.boxes)
                self.cam_n, self.cam_conf = n, round(float(r.boxes.conf.max()), 3) if n else 0.0
                ventana.append(n > 0)
                vista = r.plot()
                ahora = time.time()
                if sum(ventana) >= int(self.config["confirmar"]) and ahora - ultimo_evento >= float(self.config["espera"]):
                    ultimo_evento, self.senal_hasta = ahora, ahora + 2
                    accion = self._evento_detectado()
                    captura = capturas / f"{datetime.now():%Y%m%d_%H%M%S}.jpg"
                    cv2.imwrite(str(captura), vista)
                    registro.writerow([datetime.now().isoformat(timespec="milliseconds"), n, self.cam_conf,
                                       [[round(v) for v in c] for c in r.boxes.xyxy.tolist()],
                                       round(self.cam_fps, 1), captura.name, accion])
                    archivo.flush()
                ok, jpg = cv2.imencode(".jpg", vista, [cv2.IMWRITE_JPEG_QUALITY, 75])
                if ok:
                    self.cam_jpeg, self.cam_id = jpg.tobytes(), self.cam_id + 1
        except Exception as e:  # la cámara no debe tumbar el servidor ni dejar el dron sin control
            self.cam_error = f"error en la cámara: {e}"
            self.anotar_log(self.cam_error, "error")
        finally:
            cap.release()
            archivo.close()
            self.cam_activa = self.cam_cargando = False
            self.cam_jpeg = None
            self.auto = False
            self.anotar_log("Cámara apagada")

    def capturar(self, fuente: str) -> str:
        """Guarda la foto actual de la webcam o de la cámara del dron en resultados/capturas."""
        if fuente == "dron":
            datos = self.dron.foto if self.dron else None
            if not datos:
                raise ValueError("el dron no está mandando video")
        else:
            datos = self.cam_jpeg
            if not datos:
                raise ValueError("la cámara está apagada")
        carpeta = self.registros / "capturas"
        carpeta.mkdir(parents=True, exist_ok=True)
        ruta = carpeta / f"{fuente}_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        ruta.write_bytes(datos)
        self.anotar_log(f"Foto guardada: resultados\\capturas\\{ruta.name}", "ok")
        return ruta.name

    def pausa_resta(self) -> float:
        """Segundos que faltan de la pausa después del último vuelo (modo automático)."""
        return max(0.0, self.fin_vuelo + float(self.config["pausa"]) - time.time())

    def _evento_detectado(self) -> str:
        """Gallinazo confirmado por la cámara.

        Con el modo automático encendido y el dron listo, lanza recorrido.txt. Devuelve lo que pasó, que se
        guarda en la columna "dron" del CSV de eventos.
        """
        self.ses_detecciones += 1
        d = self.dron
        if not self.auto:
            self.anotar_log(f"Gallinazo confirmado (conf {self.cam_conf:.2f}); modo automático apagado", "deteccion")
            return "modo automatico apagado"
        if not d or not d.activo or not d.responde():
            self.anotar_log("Gallinazo confirmado, pero el dron no contesta", "error")
            return "dron sin respuesta"
        if d.volando or d.en_aire:
            return "en vuelo"
        if self.pausa_resta() > 0:
            return "pausa"
        try:
            tramos = leer_recorrido(RECORRIDO)
            self.lanzar_recorrido(tramos, "gallinazo detectado")
        except ValueError as e:
            self.anotar_log(f"Gallinazo confirmado, pero no despegó: {e}", "error")
            return f"no despego: {e}"
        self.vuelos_auto += 1
        return f"despegue {self.vuelos_auto} (plataforma)"

    # Estado para la página, contadores e historial.
    def estado(self) -> dict:
        """Todo lo que la página necesita para dibujarse; la pide cada 0,4 s."""
        d = self.dron
        info = {"conectado": bool(d and d.activo), "conectando": self.conectando, "error": self.error_dron,
                "ip": self.config["ip"]}
        if d and d.activo:
            tramo = None
            if d.tramo:
                i, mov, seg, fuerza, inicio = d.tramo
                tramo = {"indice": i, "movimiento": mov, "segundos": seg, "fuerza": fuerza,
                         "transcurrido": round(time.time() - inicio, 2)}
            info.update({
                "responde": d.responde(), "tipo": d.tipo, "formato": d.formato(), "en_aire": d.en_aire,
                "volando": d.volando, "tramo": tramo, "recorrido": self.recorrido_vuelo if d.volando else [],
                "paquetes": d.tx, "video": d.rx_video,
                "palancas": {"roll": d.roll, "pitch": d.pitch, "throttle": d.throttle, "yaw": d.yaw},
                "trim": {"pitch": d.trim_pitch, "roll": d.trim_roll},
                "toque_espera": round(max(0.0, d.ultimo_toque + SEPARACION_TOQUES - time.time()), 1),
                "manual_activo": time.time() - self.manual_t < MANUAL_TIMEOUT,
                "enlace": self.enlace, "video_dron": d.foto is not None,
            })
        return {
            "dron": info,
            "camara": {"activa": self.cam_activa, "cargando": self.cam_cargando, "error": self.cam_error,
                       "fps": round(self.cam_fps, 1), "n": self.cam_n, "conf": self.cam_conf, "auto": self.auto,
                       "senal": time.time() < self.senal_hasta, "pausa": round(self.pausa_resta(), 1),
                       "vuelos_auto": self.vuelos_auto, "cuadro": self.cam_id},
            "trim": leer_ajustes(),
            "aire_sesion": round(self.aire_sesion),
            "contadores": self.contadores(),
            "log": list(self.log)[-30:],
        }

    def _registros(self) -> dict:
        """Lee los CSV de la carpeta resultados (como mucho cada 2 s): vuelos, detecciones y un resumen por vuelo."""
        if self._cache and time.time() - self._cache_t < 2.0:
            return self._cache

        def leer(patron):
            filas = []
            for ruta in sorted(self.registros.glob(patron)):
                try:
                    with ruta.open(encoding="utf-8", newline="") as f:
                        filas += list(csv.DictReader(f))
                except (OSError, csv.Error, UnicodeDecodeError):
                    pass
            return filas

        def fecha(txt):
            try:
                return datetime.fromisoformat(txt)
            except (TypeError, ValueError):
                return None

        vuelos = [{"t": fecha(v.get("fecha_hora")), "evento": v.get("evento", ""), "detalle": v.get("detalle", ""),
                   "fecha_hora": v.get("fecha_hora", "")} for v in leer("vuelos_*.csv")]
        vuelos = [v for v in vuelos if v["t"]]
        eventos = []
        for e in leer("eventos_*.csv"):
            t = fecha(e.get("fecha_hora"))
            if t:
                try:
                    n = int(e.get("n_gallinazos") or 0)
                except ValueError:
                    n = 0
                eventos.append({"t": t, "n": n, "conf": e.get("conf_max", ""), "accion": e.get("dron") or "",
                                "fecha_hora": e.get("fecha_hora", "")})
        # Un vuelo va de "despegar" al siguiente "despegar" (o al cierre). Termina con el último aterrizaje o parada.
        lista, actual = [], None

        def cerrar_vuelo():
            if actual and actual["fin"]:
                dur = (actual["fin"] - actual["inicio"]).total_seconds()
                if 0 < dur < 600:
                    resultado = ("parada de emergencia" if actual["parada"] else
                                 "aterrizó con ayuda" if actual["ayuda"] else "aterrizó solo")
                    lista.append({"t": actual["inicio"], "inicio": actual["inicio"].isoformat(timespec="seconds"),
                                  "segundos": round(dur, 1), "resultado": resultado, "detalle": actual["detalle"]})
        for v in vuelos:
            ev = v["evento"]
            if ev == "despegar":
                cerrar_vuelo()
                actual = {"inicio": v["t"], "fin": None, "ayuda": False, "parada": False, "detalle": v["detalle"]}
            elif actual and (ev in ("aterrizar", "aterrizar_manual", "aterrizar_emergencia") or ev.startswith("apagar")):
                actual["fin"] = v["t"]
                actual["ayuda"] |= ev in ("aterrizar_manual", "aterrizar_emergencia")
                actual["parada"] |= ev.startswith("apagar")
            elif ev in ("cerrar", "conectar"):
                cerrar_vuelo()
                actual = None
        cerrar_vuelo()
        self._cache = {"vuelos": vuelos, "eventos": eventos, "lista": lista}
        self._cache_t = time.time()
        return self._cache

    def contadores(self) -> dict:
        """Cuántos gallinazos se han detectado y cuántos recorridos se han hecho: hoy, en la sesión y en total."""
        r, hoy = self._registros(), date.today()

        def par(filas):
            return {"hoy": sum(1 for f in filas if f["t"].date() == hoy), "total": len(filas)}
        recorridos = [v for v in r["vuelos"] if v["evento"] == "despegar" and "recorrido" in v["detalle"]]
        automaticos = [e for e in r["eventos"] if e["accion"].startswith("despegue")]
        aire_hoy = sum(v["segundos"] for v in r["lista"] if v["t"].date() == hoy)
        return {
            "detecciones": {**par(r["eventos"]), "sesion": self.ses_detecciones,
                            "aves_hoy": sum(e["n"] for e in r["eventos"] if e["t"].date() == hoy)},
            "recorridos": {**par(recorridos), "sesion": self.ses_recorridos},
            "automaticos": {**par(automaticos), "sesion": self.vuelos_auto},
            "aire": {"hoy": round(aire_hoy), "total": round(sum(v["segundos"] for v in r["lista"])),
                     "sesion": round(self.aire_sesion)},
        }

    def historial(self) -> dict:
        """Datos de la pestaña Historial: resumen por día, vuelos, detecciones y latencia entre detección y
        despegue.
        """
        r = self._registros()
        dias: dict[str, dict] = {}

        def dia(t):
            return dias.setdefault(t.date().isoformat(), {"fecha": t.date().isoformat(), "despegues": 0,
                                                          "detecciones": 0, "aterrizajes_auto": 0,
                                                          "aterrizajes_manual": 0, "emergencias": 0})
        despegues = []
        for v in r["vuelos"]:
            ev = v["evento"]
            if ev == "despegar":
                dia(v["t"])["despegues"] += 1
                despegues.append(v["t"])
            elif ev == "aterrizar":
                dia(v["t"])["aterrizajes_auto"] += 1
            elif ev == "aterrizar_manual":
                dia(v["t"])["aterrizajes_manual"] += 1
            elif ev.startswith("apagar"):
                dia(v["t"])["emergencias"] += 1
        latencias = []
        for e in r["eventos"]:
            dia(e["t"])["detecciones"] += 1
            if e["accion"].startswith("despegue"):
                # Latencia: tiempo entre la fila de la detección y el despegue que la siguió (menos de 3 s).
                cerca = [d for d in despegues if 0 <= (d - e["t"]).total_seconds() < 3]
                if cerca:
                    latencias.append(round((min(cerca) - e["t"]).total_seconds() * 1000, 1))
        lista = r["lista"]
        return {
            "dias": sorted(dias.values(), key=lambda x: x["fecha"])[-14:],
            "latencias_ms": latencias[-50:],
            "resumen_vuelos": [{k: v for k, v in f.items() if k != "t"} for f in lista[-60:]][::-1],
            "total_vuelos": len(lista), "solos": sum(f["resultado"] == "aterrizó solo" for f in lista),
            "segundos_aire": round(sum(f["segundos"] for f in lista)),
            "vuelos": [{"fecha_hora": v["fecha_hora"], "evento": v["evento"], "detalle": v["detalle"]}
                       for v in r["vuelos"][-80:]][::-1],
            "detecciones": [{"fecha_hora": e["fecha_hora"], "n": e["n"], "conf": e["conf"], "accion": e["accion"]}
                            for e in r["eventos"][-40:]][::-1],
        }

    def cerrar(self) -> None:
        """Al cerrar la plataforma: apaga la cámara y cierra el dron (si está en el aire, primero aterriza)."""
        self.cam_activa = False
        if self.dron:
            self.dron.cerrar()  # si sigue en el aire, primero manda aterrizar


# Servidor web local: traduce cada petición de la página a un método de Plataforma.
def crear_manejador(p: Plataforma):
    """Clase que atiende las peticiones del navegador; cada petición corre en su propio hilo."""
    class Manejador(BaseHTTPRequestHandler):
        def log_message(self, *args):  # sin una línea por cada petición en la consola
            pass

        def responder(self, codigo: int, datos, tipo: str = "application/json") -> None:
            cuerpo = datos if isinstance(datos, bytes) else json.dumps(datos, ensure_ascii=False).encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(cuerpo)

        def do_GET(self):
            """Página, estado, configuración, recorridos, historial y video."""
            ruta = self.path.split("?")[0]
            if ruta in ("/", "/index.html"):
                self.responder(200, WEB.read_bytes(), "text/html; charset=utf-8")
            elif ruta == "/api/estado":
                self.responder(200, p.estado())
            elif ruta == "/api/config":
                self.responder(200, p.config)
            elif ruta == "/api/recorrido":
                try:
                    self.responder(200, {"tramos": tramos_json(leer_recorrido(RECORRIDO))})
                except (OSError, ValueError) as e:
                    self.responder(200, {"tramos": [], "error": str(e)})
            elif ruta == "/api/biblioteca":
                lista = []
                for archivo in sorted(BIBLIOTECA.glob("*.txt")):
                    try:
                        lista.append({"nombre": archivo.stem, "tramos": tramos_json(leer_recorrido(archivo))})
                    except (OSError, ValueError):
                        pass
                self.responder(200, lista)
            elif ruta == "/api/historial":
                self.responder(200, p.historial())
            elif ruta == "/video":
                self.video()
            elif ruta == "/video_dron":
                self.video_dron()
            else:
                self.responder(404, {"error": "no existe"})

        def video(self):
            """Video de la webcam como MJPEG: el navegador cambia la imagen cada vez que llega un JPEG nuevo."""
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=cuadro")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            ultimo = -1
            try:
                while p.cam_activa or p.cam_cargando:
                    if p.cam_jpeg is not None and p.cam_id != ultimo:
                        ultimo, jpg = p.cam_id, p.cam_jpeg
                        self.wfile.write(b"--cuadro\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def video_dron(self):
            """Video de la cámara del dron (lo que llega por UDP 8080), también como MJPEG."""
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=cuadro")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            ultimo = None
            try:
                while p.dron and p.dron.activo:
                    foto = p.dron.foto
                    if foto is not None and foto is not ultimo:
                        ultimo = foto
                        self.wfile.write(b"--cuadro\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(foto)).encode() + b"\r\n\r\n" + foto + b"\r\n")
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_POST(self):
            """Órdenes de la página. Un error de validación vuelve como 400 con un mensaje que la página muestra."""
            largo = int(self.headers.get("Content-Length", 0) or 0)
            try:
                datos = json.loads(self.rfile.read(largo) or b"{}")
            except ValueError:
                datos = {}
            ruta = self.path.split("?")[0]
            try:
                resultado = self.accion(ruta, datos)
                self.responder(200, {"ok": True, **(resultado or {})})
            except (ValueError, TypeError, KeyError) as e:
                self.responder(400, {"ok": False, "error": str(e)})
            except OSError as e:
                self.responder(500, {"ok": False, "error": f"no pude guardar: {e}"})

        def accion(self, ruta: str, d: dict):
            """Tabla de órdenes: ruta de la API -> método de Plataforma."""
            if ruta == "/api/conectar":
                p.conectar(str(d.get("ip") or p.config["ip"]).strip())
            elif ruta == "/api/desconectar":
                p.desconectar()
            elif ruta == "/api/trim":
                p.poner_trim(int(d["pitch"]), int(d["roll"]))
            elif ruta == "/api/recorrido":
                tramos = validar_tramos(d.get("tramos"))
                escribir_recorrido(RECORRIDO, tramos, d.get("nombre", ""))
                p.anotar_log(f"Recorrido del modo automático guardado ({len(tramos)} tramos)", "ok")
            elif ruta == "/api/biblioteca":
                nombre = nombre_valido(str(d.get("nombre", "")))
                tramos = validar_tramos(d.get("tramos"))
                escribir_recorrido(BIBLIOTECA / f"{nombre}.txt", tramos, nombre)
                p.anotar_log(f"Recorrido '{nombre}' guardado en la biblioteca", "ok")
                return {"nombre": nombre}
            elif ruta == "/api/biblioteca/borrar":
                archivo = BIBLIOTECA / f"{nombre_valido(str(d.get('nombre', '')))}.txt"
                if archivo.exists():
                    archivo.unlink()
                    p.anotar_log(f"Recorrido '{archivo.stem}' borrado de la biblioteca")
            elif ruta == "/api/volar":
                tramos = leer_recorrido(RECORRIDO) if d.get("activo") else validar_tramos(d.get("tramos"))
                p.lanzar_recorrido(tramos, "recorrido activo" if d.get("activo") else "editor")
            elif ruta == "/api/capturar":
                return {"archivo": p.capturar(str(d.get("fuente", "webcam")))}
            elif ruta == "/api/despegar":
                p.despegar_manual()
            elif ruta == "/api/aterrizar":
                p.aterrizar()
            elif ruta == "/api/emergencia":
                p.emergencia()
            elif ruta == "/api/palancas":
                p.palancas(d)
            elif ruta == "/api/camara":
                if d.get("encender"):
                    p.encender_camara(int(d.get("indice", p.config["camara"])))
                else:
                    p.apagar_camara()
            elif ruta == "/api/auto":
                if d.get("activo") and not p.cam_activa:
                    raise ValueError("enciende primero la cámara")
                p.auto = bool(d.get("activo"))
                p.anotar_log("Modo automático " + ("ENCENDIDO: cada gallinazo confirmado lanza el recorrido"
                                                   if p.auto else "apagado"), "ok" if p.auto else "info")
            elif ruta == "/api/config":
                for clave, valor in d.items():
                    if clave in CONFIG_INICIAL and clave != "ip":
                        tipo = type(CONFIG_INICIAL[clave])
                        p.config[clave] = bool(valor) if tipo is bool else tipo(valor)
                p.guardar_config()
                if p.dron:
                    p.dron.paquetes_toque = max(1, int(p.config["toque"]))
            else:
                raise ValueError("acción desconocida")
    return Manejador


def main() -> None:
    """Arranca el servidor en 127.0.0.1 (solo este PC) y abre el navegador."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--puerto", type=int, default=8765)
    ap.add_argument("--registros", default=str(AQUI.parent / "resultados"))
    ap.add_argument("--no-abrir", action="store_true", help="no abrir el navegador solo")
    args = ap.parse_args()

    url = f"http://localhost:{args.puerto}"
    plataforma = Plataforma(Path(args.registros))
    try:
        servidor = ThreadingHTTPServer(("127.0.0.1", args.puerto), crear_manejador(plataforma))
    except OSError:
        print(f"El puerto {args.puerto} ya esta en uso: la plataforma ya debe estar abierta en otra ventana.")
        print(f"Abriendo {url} en el navegador...")
        webbrowser.open(url)
        time.sleep(3)
        return
    servidor.daemon_threads = True
    print("=" * 64)
    print(f"  PLATAFORMA DEL DRON EMAS abierta en {url}")
    print("  Deja esta ventana abierta mientras uses la plataforma.")
    print("  Para cerrar: Ctrl+C aqui (si el dron esta en el aire, primero aterriza).")
    print("=" * 64)
    if not args.no_abrir:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando la plataforma...")
    finally:
        plataforma.cerrar()
        servidor.server_close()


if __name__ == "__main__":
    main()
