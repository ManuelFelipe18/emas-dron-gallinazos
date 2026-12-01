"""Control por WiFi del dron KK5. Es la capa que habla directamente con el dron.

El KK5 es un dron de juguete que se maneja con la app de celular WiFi_CAM. Este archivo hace lo mismo que la
app: el PC se conecta a la red WiFi que crea el dron y le manda, 25 veces por segundo, un paquete UDP con la
posición de las cuatro palancas y de los botones. detectar_camara.py y plataforma.py usan la clase Dron de este
archivo; ninguno de los dos le habla al dron por su cuenta.

Protocolo (sacado de la app WiFi_CAM 6.1.8, decompilada en el proyecto turbodrone, docs/research/wifi_cam.md, y
comprobado con el KK5 en las pruebas del 5 al 30 de noviembre):
  - El dron es 192.168.4.153. El PC tiene que estar conectado a la red WiFi del dron.
  - 42 76 a UDP 8080 arranca el video. El dron contesta por ese puerto con su tipo de cámara:
        55 00 01 00 00 00 01 99 -> tipo 1, control con paquetes de 8 bytes
        55 00 02 00 00 00 02 99 -> tipo 2, control con paquetes de 20 bytes (el KK5 es tipo 2)
    y después manda el video en datagramas de 1472 bytes (un JPEG partido en trozos).
  - Control a UDP 8090, continuo (25 paquetes por segundo):
        corto (8 B):  66 roll pitch throttle yaw flags xor(1..5) 99
        largo (20 B): 66 14 roll pitch throttle yaw flags1 flags2 0.. xor(2..17) 99
    Cada palanca es un byte de 0 a 255 con el centro en 0x80 (128): roll = lado, pitch = adelante/atrás,
    throttle = altura, yaw = giro sobre sí mismo.
    Corto: 0x01 despegar, 0x02 aterrizar, 0x04 emergencia.
    Largo: despegar y aterrizar comparten el bit 0x01 de flags1 (un toque despega y el siguiente aterriza, como
    el botón del control remoto); emergencia es 0x02 y apaga los motores al instante.
  - 42 77 a 8080 detiene el video. El KK5 no confirma los paquetes de control: se mandan sin respuesta.

Uso (normalmente desde los .bat del kit):
  python dron_wifi_cam.py --verificar     revisa la conexión; el dron NO despega (2_REVISAR_CONEXION_DRON)
  python dron_wifi_cam.py --helices       hélices 2 s y se apagan, con el dron sujeto (3_PRUEBA_HELICES)
  python dron_wifi_cam.py --apagar        parada de emergencia: apaga las hélices (APAGAR_HELICES)
  python dron_wifi_cam.py --despegue      un vuelo: despega, espera, aterriza (pide escribir SI)
  python dron_wifi_cam.py --recorrido     despega, hace recorrido.txt y aterriza (pide escribir SI)
  python dron_wifi_cam.py --aterrizar     toque de aterrizaje automático (solo con el dron en el aire)
  python dron_wifi_cam.py --manual        Enter = un vuelo
  python dron_wifi_cam.py --serial COM7   quedó del plan con la cámara AMB82-mini; el proyecto ya no lo usa
Ctrl+C: en la prueba de hélices las apaga; en pleno vuelo manda el aterrizaje automático (nunca la parada de
emergencia, que apaga los motores en el aire).
"""
from __future__ import annotations

import argparse
import csv
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

IP_DRON = "192.168.4.153"
PUERTO_VIDEO, PUERTO_CONTROL = 8080, 8090
INICIO, FIN = 0x66, 0x99  # primer y último byte de cada paquete de control
DESPEGAR, ATERRIZAR, EMERGENCIA = 0x01, 0x02, 0x04  # botones (formato corto; ver paquete_extendido)
NEUTRO = 0x80  # palanca en el centro (128)
VIDEO_ON, VIDEO_OFF = b"\x42\x76", b"\x42\x77"
# Respuesta del dron a VIDEO_ON: según el tipo se usa el formato de 8 o de 20 bytes.
TIPOS = {b"\x55\x00\x01\x00\x00\x00\x01\x99": 1, b"\x55\x00\x02\x00\x00\x00\x02\x99": 2}
HZ = 25  # paquetes de control por segundo, el mismo ritmo de la app
KIT = Path(__file__).resolve().parents[2]  # carpeta prueba_dron_kk5

# Redes de otras familias de drones de juguete (turbodrone): sirven para decir qué dron es si no es WiFi_CAM.
FAMILIAS = {
    "192.168.4.": "WiFi_CAM (la esperada para el KK5)",
    "192.168.1.": "RC UFO / KY UFO (dron 192.168.1.1, puerto 7099) o el router de una casa",
    "172.16.10.": "S2x / app com.vison.macrochip (dron 172.16.10.1)",
    "192.168.169.": "WiFi UAV (dron 192.168.169.1, puerto 8800)",
    "192.168.8.": "KY FPV / Jieli (dron 192.168.8.15)",
    "172.16.11.": "X69 / app com.lg.drone (dron 172.16.11.1)",
}


ESPERA_BAJADA_S = 5.0  # palancas quietas mientras el dron hace su aterrizaje automático
# "Toque" del botón compartido despegar/aterrizar (formato de 20 bytes). Con la bandera sostenida 1,5 s (5-nov)
# el KK5 lo tomó como dos toques y no aterrizó; con 3 paquetes (0,12 s, 17-nov) fue muy corto. Con 10 paquetes
# (0,4 s, como una presión normal del dedo) despega con un toque y aterriza con el siguiente: es el valor en uso.
PAQUETES_TOQUE = 10    # 10 paquetes = 0,4 s
RECORRIDO = Path(__file__).resolve().parents[1] / "recorrido.txt"  # tramos que hace el dron en cada detección
# Movimientos que se pueden escribir en recorrido.txt -> (palanca que mueven, sentido). Sentido +1 sube el valor
# de esa palanca por encima de su base y -1 lo baja. Confirmado con el trim en el KK5 el 17-nov:
# pitch menor = hacia atrás, roll menor = hacia la izquierda.
MOVIMIENTOS = {"adelante": ("pitch", 1), "atras": ("pitch", -1), "izquierda": ("roll", -1),
               "derecha": ("roll", 1), "subir": ("throttle", 1), "bajar": ("throttle", -1), "quieto": (None, 0),
               # Giro sobre sí mismo (yaw). Se agregó el 29-nov y se usó en los recorridos del 30-nov.
               # Si en algún momento gira al revés de lo que dice el nombre, se cambian estos dos signos.
               "girar_derecha": ("yaw", 1), "girar_izquierda": ("yaw", -1)}
# Trim: cuánto se corren del centro las palancas de avance (pitch) y de lado (roll) para que el dron no se vaya
# solo hacia un lado. Lo guardan la plataforma (pestaña Ajustes) o extras\VUELO_5_corregir_deriva.
AJUSTES = Path(__file__).resolve().parents[1] / "ajustes.txt"


def leer_ajustes() -> dict[str, int]:
    """Lee programa/ajustes.txt (líneas trim_pitch=... y trim_roll=...). Un valor ilegible cuenta como 0."""
    valores = {"trim_pitch": 0, "trim_roll": 0}
    if AJUSTES.exists():
        for linea in AJUSTES.read_text(encoding="utf-8").splitlines():
            clave, _, valor = linea.partition("=")
            if clave.strip() in valores:
                try:
                    valores[clave.strip()] = int(valor.strip())
                except ValueError:
                    pass
    return valores


def leer_recorrido(ruta: str | Path = RECORRIDO) -> list[tuple[str, float, int]]:
    """Lee recorrido.txt y devuelve los tramos [(movimiento, segundos, fuerza), ...].

    Una línea por tramo: "movimiento segundos fuerza" (fuerza 0-100; quieto no la usa). Lo que va después de #
    es comentario. Si una línea está mal, el error dice cuál y no se vuela nada: es mejor no despegar que hacer
    un recorrido a medias.
    """
    tramos = []
    for n, linea in enumerate(Path(ruta).read_text(encoding="utf-8").splitlines(), 1):
        partes = linea.split("#")[0].split()
        if not partes:
            continue
        movimiento = partes[0].lower()
        try:
            if movimiento not in MOVIMIENTOS:
                raise ValueError(f"movimiento '{partes[0]}' no existe (usa: {', '.join(MOVIMIENTOS)})")
            segundos = float(partes[1].replace(",", "."))
            fuerza = int(partes[2]) if len(partes) > 2 else 0
            if not 0 < segundos <= 10 or not 0 <= fuerza <= 100:
                raise ValueError("los segundos van de 0 a 10 y la fuerza de 0 a 100")
        except (IndexError, ValueError) as e:
            raise ValueError(f"{Path(ruta).name}, linea {n} ('{linea.strip()}'): {e}") from None
        tramos.append((movimiento, segundos, fuerza))
    if not tramos:
        raise ValueError(f"{Path(ruta).name} no tiene tramos")
    return tramos


def hora() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def dormir(segundos: float) -> None:
    """Espera aunque presionen Ctrl+C: un aterrizaje no se corta a la mitad."""
    fin = time.time() + segundos
    while (resta := fin - time.time()) > 0:
        try:
            time.sleep(min(resta, 0.2))
        except KeyboardInterrupt:
            print("  (aterrizando, espera)")


def corregir(valor: int) -> int:
    # Ningún byte de datos puede valer igual que los marcadores de inicio (0x66) o fin (0x99): el dron creería que
    # ahí empieza o termina un paquete. La app lo resuelve sumando 1, y aquí se hace igual.
    valor &= 0xFF
    return valor + 1 if valor in (INICIO, FIN) else valor


def paquete_corto(flags: int, roll: int = NEUTRO, pitch: int = NEUTRO, throttle: int = NEUTRO,
                  yaw: int = NEUTRO) -> bytes:
    """Paquete de 8 bytes (drones tipo 1). El byte 6 es el XOR de los bytes 1 a 5: con él el dron descarta paquetes
    dañados.
    """
    p = bytearray([INICIO, corregir(roll), corregir(pitch), corregir(throttle), corregir(yaw), flags & 0xFF, 0, FIN])
    xor = 0
    for b in p[1:6]:
        xor ^= b
    p[6] = corregir(xor)
    return bytes(p)


def paquete_extendido(flags: int, roll: int = NEUTRO, pitch: int = NEUTRO, throttle: int = NEUTRO,
                      yaw: int = NEUTRO) -> bytes:
    """Paquete de 20 bytes (drones tipo 2, como el KK5).

    Byte 0 = 0x66, byte 1 = 0x14 (20, el largo), bytes 2 a 5 = palancas, byte 6 = botones (0x01 despegar o
    aterrizar, 0x02 emergencia), bytes 7 a 17 en cero, byte 18 = XOR de los bytes 2 a 17, byte 19 = 0x99. Recibe
    las banderas del formato corto (DESPEGAR, ATERRIZAR, EMERGENCIA) y las traduce a este formato.
    """
    p = bytearray(20)
    p[0], p[1] = INICIO, 0x14
    p[2:6] = bytes([corregir(roll), corregir(pitch), corregir(throttle), corregir(yaw)])
    p[6] = (0x01 if flags & (DESPEGAR | ATERRIZAR) else 0) | (0x02 if flags & EMERGENCIA else 0)
    xor = 0
    for b in p[2:18]:
        xor ^= b
    p[18], p[19] = corregir(xor), FIN
    return bytes(p)


class Dron:
    """Conexión con un dron WiFi_CAM y las maniobras que usa el proyecto.

    Al crearse arranca dos hilos: _enviar manda las palancas 25 veces por segundo (el dron necesita ese flujo
    continuo, como si el control remoto estuviera prendido) y _recibir escucha el video y las respuestas del
    dron. Las maniobras (vuelo, recorrido, aterrizar, apagar) solo cambian los atributos roll, pitch, throttle,
    yaw y flags; el que los transmite es el hilo _enviar.
    """
    def __init__(self, ip: str = IP_DRON, extendido: bool | None = None, trim_roll: int | None = None,
                 trim_pitch: int | None = None, registro: str | Path | None = None, espera_tipo: float = 3.0,
                 pulso: float = 1.0, toque: int = PAQUETES_TOQUE):
        """Conecta con el dron y arranca los hilos de envío y recepción.

        - extendido=None: pregunta al dron su tipo de cámara y elige el formato solo (como la app).
        - trim None: usa el de programa/ajustes.txt.
        - toque: paquetes que dura el toque del botón despegar/aterrizar (10 = 0,4 s).
        """
        self.ip = ip
        ajustes = leer_ajustes()
        self.trim_roll = ajustes["trim_roll"] if trim_roll is None else trim_roll
        self.trim_pitch = ajustes["trim_pitch"] if trim_pitch is None else trim_pitch
        # Palancas que salen en cada paquete. En reposo, avance y lado quedan en el trim, no en el centro.
        self.roll, self.pitch, self.throttle = NEUTRO + self.trim_roll, NEUTRO + self.trim_pitch, NEUTRO
        self.yaw = NEUTRO
        # flags = botones presionados; _quedan = en cuántos paquetes más va el botón (lo descuenta _enviar).
        self.flags, self.pulso_s, self._quedan = 0, pulso, 0
        self.paquetes_toque, self.ultimo_toque = max(1, toque), 0.0
        # activo: los hilos siguen corriendo. volando: hay una maniobra en curso (vuelo, recorrido o prueba).
        # en_aire: el programa cree que el dron está arriba; de eso depende si un toque aterriza o despega.
        # helices: la prueba de hélices está encendida.
        self.activo, self.volando, self.en_aire, self.helices = True, False, False, False
        self.tramo = None  # (número, movimiento, segundos, fuerza, hora de inicio) del recorrido en curso
        # Aterrizar y apagar pueden llegar a la vez desde hilos distintos (teclas, cámara, plataforma): el candado los
        # pone en fila.
        self._candado = threading.Lock()
        self.tipo = 0
        # Contadores para el diagnóstico: paquetes enviados y recibidos (video, confirmaciones, otros).
        self.tx = self.rx_video = self.rx_ack = self.rx_otros = 0
        self.ultimo_rx = 0.0
        self.foto: bytes | None = None  # último JPEG completo de la cámara del dron
        self._cuadro, self._id = bytearray(), None
        self.registro = Path(registro) if registro else None
        # Un solo socket UDP para todo: manda a 8080 y 8090 y recibe lo que conteste el dron.
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            # En Windows un "puerto cerrado" del otro lado rompe recvfrom; esto lo desactiva.
            self.sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        self.sock.bind(("", 0))  # puerto local libre; el dron responde a ese puerto
        self.sock.settimeout(0.3)
        # Primero arranca el hilo que escucha y luego se pide el video (VIDEO_ON): el dron contesta con su tipo de
        # cámara y empieza a mandar imagen.
        threading.Thread(target=self._recibir, daemon=True).start()
        self._mandar(VIDEO_ON, PUERTO_VIDEO)
        # Formato automático: se espera hasta espera_tipo segundos a que el dron diga su tipo, repitiendo la petición
        # cada segundo por si se perdió. Si no contesta, se usa el formato corto.
        if extendido is None:
            limite, reenvio = time.time() + espera_tipo, time.time() + 1.0
            while not self.tipo and time.time() < limite:
                time.sleep(0.05)
                if time.time() >= reenvio:
                    self._mandar(VIDEO_ON, PUERTO_VIDEO)
                    reenvio += 1.0
            extendido = self.tipo == 2
        self.extendido = extendido
        self.armar = paquete_extendido if extendido else paquete_corto
        self.anotar("conectar", f"ip={ip} tipo_camara={self.tipo or 'sin_respuesta'} formato={self.formato()} "
                                f"trim_pitch={self.trim_pitch} trim_roll={self.trim_roll}")
        # Desde aquí salen los 25 paquetes por segundo, con las palancas en reposo (trim) mientras nadie las mueva.
        threading.Thread(target=self._enviar, daemon=True).start()

    # Red: envío y recepción por UDP. _recibir y _enviar corren cada uno en su hilo.
    def _mandar(self, datos: bytes, puerto: int) -> None:
        """Manda un datagrama. Si el WiFi se cae, sendto falla: se ignora y el siguiente paquete sale 40 ms
        después.
        """
        try:
            self.sock.sendto(datos, (self.ip, puerto))
        except OSError:
            pass

    def _recibir(self) -> None:
        """Hilo que escucha al dron y clasifica lo que llega.

        La respuesta con el tipo de cámara fija self.tipo; los paquetes de 8 bytes por 8090 serían
        confirmaciones (el KK5 no las manda); lo que mide más de 8 bytes es un trozo de video y se junta en
        self.foto.
        """
        while self.activo:
            try:
                datos, (_, puerto) = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if not self.activo:
                    break
                time.sleep(0.05)
                continue
            self.ultimo_rx = time.time()
            if datos in TIPOS:
                self.tipo = TIPOS[datos]
            elif puerto == PUERTO_CONTROL and len(datos) == 8:
                self.rx_ack += 1
            elif len(datos) > 8:
                self.rx_video += 1
                self._juntar_foto(datos)
            else:
                self.rx_otros += 1

    def _juntar_foto(self, d: bytes) -> None:
        # Cabecera de 8 bytes: [0] id del cuadro, [1] 1 = último trozo; desde [8] van trozos de un JPEG.
        if d[0] != self._id:
            self._id, self._cuadro = d[0], bytearray()
        self._cuadro.extend(d[8:])
        if d[1] == 1:
            fin = self._cuadro.rfind(b"\xff\xd9")
            if self._cuadro[:2] == b"\xff\xd8" and fin > 0:
                self.foto = bytes(self._cuadro[:fin + 2])
            self._id, self._cuadro = None, bytearray()

    def _enviar(self) -> None:
        """Hilo que manda el paquete de control 25 veces por segundo mientras la conexión está activa."""
        # La app manda control sin parar; si se deja de enviar, el dron puede entrar en modo de falla.
        siguiente = time.perf_counter()
        while self.activo:
            self._mandar(self.armar(self.flags, self.roll, self.pitch, self.throttle, self.yaw), PUERTO_CONTROL)
            self.tx += 1
            # Toque en curso: el botón va solo en los paquetes que quedan y luego se suelta.
            if self._quedan:
                self._quedan -= 1
                if not self._quedan:
                    self.flags = 0
            if self.tx % (2 * HZ) == 0 and not self.responde():
                self._mandar(VIDEO_ON, PUERTO_VIDEO)  # si el dron dejó de hablar, se le vuelve a pedir el video
            # Reloj fijo: si un envío se demora, el siguiente sale antes y el promedio sigue en 25 por segundo.
            siguiente += 1 / HZ
            time.sleep(max(0.0, siguiente - time.perf_counter()))

    # Estado y registro.
    def formato(self) -> str:
        return "20 bytes" if self.extendido else "8 bytes"

    def responde(self) -> bool:
        """El dron cuenta como conectado si mandó algo (video o respuesta) en los últimos 2 s."""
        return time.time() - self.ultimo_rx < 2.0

    def estado(self) -> str:
        if self.responde():
            return f"DRON conectado: tipo {self.tipo or '?'}, paquetes de {self.formato()}"
        return "DRON SIN RESPUESTA: revisa el WiFi del dron"

    def anotar(self, evento: str, detalle: str = "") -> None:
        """Agrega una fila a resultados/vuelos_AAAA-MM-DD.csv, con la hora al milisegundo.

        De estos archivos salen el historial y los contadores de la plataforma y el análisis de los vuelos de
        noviembre.
        """
        if not self.registro:
            return
        self.registro.mkdir(parents=True, exist_ok=True)
        ruta = self.registro / f"vuelos_{datetime.now():%Y-%m-%d}.csv"
        nuevo = not ruta.exists()
        with ruta.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if nuevo:
                w.writerow(["fecha_hora", "evento", "detalle", "paquetes_enviados", "video_recibido",
                            "confirmaciones_8090", "tipo_camara"])
            w.writerow([datetime.now().isoformat(timespec="milliseconds"), evento, detalle, self.tx,
                        self.rx_video, self.rx_ack, self.tipo])

    # Maniobras. Todas cambian palancas o banderas; el hilo _enviar las transmite.
    def pulso(self, flag: int, segundos: float | None = None) -> None:
        """Sostiene una bandera unos segundos. Se usa en el formato de 8 bytes; en el KK5 los botones van con
        toque().
        """
        self.flags = flag
        time.sleep(self.pulso_s if segundos is None else segundos)
        if self.flags == flag:  # si mientras tanto mandaron apagar, no se le corta la parada de emergencia
            self.flags = 0

    def toque(self, flag: int, paquetes: int | None = None) -> None:
        """Presiona un botón solo durante los próximos `paquetes` paquetes, como un toque corto en la app.

        Espera a que _enviar los haya mandado (con 0,5 s de margen) y guarda la hora en ultimo_toque. La tecla a
        y la plataforma la consultan para no dar dos toques seguidos, que el dron tomaría como aterrizar y
        volver a despegar.
        """
        paquetes = paquetes or self.paquetes_toque
        self._quedan, self.flags = paquetes, flag
        limite = time.time() + paquetes / HZ + 0.5
        while self._quedan and time.time() < limite:
            time.sleep(0.01)
        self.flags = 0
        self.ultimo_toque = time.time()

    def aterrizar(self, motivo: str = "aterrizar", forzar: bool = False) -> None:
        """Aterrizaje automático del dron (baja suave solo), como el botón de aterrizar de la app.

        Formato de 20 bytes (el KK5 es tipo 2): despegar y aterrizar son el MISMO botón y alterna. Con la
        bandera sostenida 1,5 s (prueba del 5-nov) el dron no aterrizó: lo tomó como dos toques. Con el toque de
        10 paquetes (0,4 s) aterriza. El toque solo se manda si el dron está en el aire o con forzar=True,
        porque con el dron en el piso ese mismo toque lo haría despegar.

        Formato de 8 bytes: la bandera 0x02 es solo de aterrizar.

        Después se esperan 5 s con las palancas quietas mientras el dron baja.
        """
        with self._candado:
            if self.extendido and not (self.en_aire or forzar):
                return
            self.en_aire = False
            self.anotar(motivo, f"toque={self.paquetes_toque} paquetes" if self.extendido else "")
            print(f"{hora()}  ATERRIZAR (aterrizaje automatico del dron)")
            if self.extendido:
                self.toque(ATERRIZAR)
            else:
                self.pulso(ATERRIZAR, 1.0)
        dormir(ESPERA_BAJADA_S)
        print(f"{hora()}  Aterrizaje terminado")

    def vuelo(self, segundos_arriba: float = 1.0, subir: float = 0.0) -> None:
        """Vuelo corto: despega con el toque, sube un poco más si se pide, espera `segundos_arriba` y aterriza."""
        self.volando = True
        try:
            print(f"{hora()}  DESPEGAR")
            self.anotar("despegar")
            self.en_aire = True
            self.toque(DESPEGAR)  # 17-nov: con el toque corto (tecla a) el KK5 vuela estable; sostenido 1 s, no
            if subir > 0:  # palanca de altura arriba un momento, por si el despegue automático queda muy bajo
                self.throttle = 0xC0
                time.sleep(subir)
                self.throttle = NEUTRO
            print(f"{hora()}  En el aire {segundos_arriba:g} s")
            time.sleep(segundos_arriba)
            self.aterrizar()
            self.anotar("vuelo_terminado")
        finally:
            self.volando = False

    def recorrido(self, tramos: list[tuple[str, float, int]]) -> None:
        """Despega con el toque corto, hace los tramos de recorrido.txt en orden y aterriza.

        Cada tramo corre una palanca sobre su base (el trim): la fuerza de 0 a 100 se pasa a pasos de palanca
        con fuerza × 1,27, así que fuerza 100 = 127 pasos, del centro al tope. Al terminar cada tramo las
        palancas vuelven a la base, de modo que el siguiente empieza con el dron quieto. Si en medio mandan
        aterrizar (tecla a) o apagar (tecla e), en_aire pasa a False, el recorrido se corta y las palancas
        vuelven al trim. self.tramo dice qué tramo va corriendo; la plataforma lo muestra en vivo.
        """
        self.volando = True
        # Base = palancas en reposo al despegar (avance y lado con el trim).
        base = {"roll": self.roll, "pitch": self.pitch, "throttle": self.throttle, "yaw": self.yaw}
        try:
            print(f"{hora()}  DESPEGAR (recorrido de {len(tramos)} tramos)")
            self.anotar("despegar", f"recorrido de {len(tramos)} tramos")
            self.en_aire = True
            self.toque(DESPEGAR)
            for i, (movimiento, segundos, fuerza) in enumerate(tramos):
                if not self.en_aire:
                    break
                self.tramo = (i, movimiento, segundos, fuerza, time.time())
                eje, signo = MOVIMIENTOS[movimiento]
                if eje:
                    # Mueve solo la palanca del tramo: base ± fuerza × 1,27, limitada a 0-255. Con trim_pitch -93 la
                    # base de avance es 35, así que hacia atrás solo quedan 35 pasos y hacia adelante 220: por eso los
                    # recorridos giran y siguen hacia adelante en vez de devolverse.
                    setattr(self, eje, max(0, min(255, base[eje] + signo * round(fuerza * 1.27))))
                detalle = f"{movimiento} {segundos:g} s" + (f" fuerza {fuerza}" if eje else "")
                print(f"{hora()}  {detalle}")
                self.anotar("tramo", detalle)
                fin = time.time() + segundos
                # Espera en pasos de 20 ms para notar enseguida un aterrizaje o una parada pedidos desde otro hilo.
                while self.en_aire and time.time() < fin:
                    time.sleep(0.02)
                self.roll, self.pitch, self.throttle, self.yaw = base["roll"], base["pitch"], base["throttle"], base["yaw"]
            self.aterrizar()
            self.anotar("recorrido_terminado")
        finally:
            self.roll, self.pitch, self.throttle, self.yaw = base["roll"], base["pitch"], base["throttle"], base["yaw"]
            self.tramo = None
            self.volando = False

    def apagar(self, motivo: str = "apagar_helices") -> None:
        """Parada de emergencia: apaga los motores al instante (en el aire, el dron cae).

        Tiene bit propio y no alterna, así que se puede sostener: se manda 1 s para que llegue aunque se pierda
        algún paquete. La usan la tecla e, el botón rojo de la plataforma y APAGAR_HELICES.bat.
        """
        with self._candado:
            self.en_aire = self.helices = False
            self.anotar(motivo)
            print(f"{hora()}  APAGAR HELICES (parada de emergencia)")
            self.flags = EMERGENCIA
            dormir(1.0)
            self.flags = 0
        print(f"{hora()}  Helices apagadas")

    def prueba_helices(self, segundos: float = 2.0, acelerador: int | None = None) -> None:
        """Enciende las hélices con el botón de despegar y las apaga a los `segundos` (paso 3).

        El protocolo no tiene una orden de "solo encender motores": el botón de despegar los enciende y el dron
        empieza a subir (el 6-nov subió unos 40 cm en 2 s). Por eso el dron tiene que estar PEGADO con cinta.
        `acelerador` (0-255, centro 128) deja la palanca de altura abajo mientras arranca, para pedir poca
        potencia; no está comprobado que el KK5 la obedezca al arrancar (en el aire ignoró la palanca de altura
        en 50, 5-nov). Si `segundos` es menor que el pulso, el botón se suelta antes y la parada llega a tiempo.
        """
        self.volando = True
        try:
            inicio = time.time()
            if acelerador is not None:
                self.throttle = max(0, min(255, acelerador))
            print(f"{hora()}  ENCENDER HELICES (palanca de altura en {self.throttle})")
            self.anotar("helices_encender", f"acelerador={self.throttle} pulso={min(self.pulso_s, segundos):g}")
            self.en_aire = self.helices = True
            self.flags = DESPEGAR
            while self.helices and time.time() < inicio + min(self.pulso_s, segundos):
                time.sleep(0.01)
            if self.flags == DESPEGAR:  # si mientras tanto mandaron apagar, no se le corta la parada
                self.flags = 0
            while self.helices and time.time() < inicio + segundos:
                time.sleep(0.01)
            if self.helices:  # si nadie las apagó antes (q o Ctrl+C)
                self.apagar()
            self.anotar("helices_terminado")
        finally:
            self.throttle = NEUTRO
            self.volando = False

    def detener(self, motivo: str) -> None:
        """Lo que toque según la prueba: apagar hélices (dron sujeto) o aterrizar (vuelo)."""
        if self.helices:
            self.apagar(motivo)
        elif self.en_aire:
            self.aterrizar(motivo)

    def cerrar(self) -> None:
        """Detiene el dron si hace falta, apaga el video y cierra la conexión."""
        if self.en_aire:
            self.detener("detener_al_cerrar")
        with self._candado:  # deja terminar un apagado o un aterrizaje que esté en curso en otro hilo
            self._mandar(VIDEO_OFF, PUERTO_VIDEO)
            self.anotar("cerrar")
            self.activo = False
        time.sleep(0.1)
        self.sock.close()


# Revisión de la red (paso 2 del kit).
def red_wifi() -> str:
    """Nombre de la red WiFi a la que está conectado el PC (Windows: netsh wlan show interfaces)."""
    try:
        salida = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return "?"
    for linea in salida.decode("cp850", errors="ignore").splitlines():
        clave, _, valor = linea.partition(":")
        if clave.strip() == "SSID":
            return valor.strip()
    return "ninguna"


def ip_local_hacia(ip: str) -> str:
    """IP que usa el PC para llegar al dron. En UDP, connect() no manda nada: solo averigua por qué interfaz
    saldría.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, PUERTO_VIDEO))
        return s.getsockname()[0]
    except OSError:
        return "sin red"
    finally:
        s.close()


def verificar(ip: str, segundos: float, registros: Path) -> bool:
    """Paso 2 del kit: revisa la red y escucha al dron unos segundos, sin despegar.

    Guarda un informe en resultados/verificacion_*.txt y, si llegó video, una foto tomada por el dron.
    """
    informe: list[str] = []

    def decir(texto: str = "") -> None:
        print(texto)
        informe.append(texto)

    decir(f"REVISION DE LA CONEXION CON EL DRON - {datetime.now():%Y-%m-%d %H:%M:%S}")
    decir("El dron NO va a despegar en esta prueba.\n")
    ssid, ip_pc = red_wifi(), ip_local_hacia(ip)
    decir(f"Red WiFi del PC: {ssid}")
    decir(f"IP del PC:       {ip_pc}")
    familia = next((n for pref, n in FAMILIAS.items() if ip_pc.startswith(pref)), None)
    en_red = ip_pc.startswith(ip.rsplit(".", 1)[0] + ".") or ip.startswith("127.")
    if en_red:
        decir("[OK] El PC esta en la red del dron.")
    else:
        decir(f"[X]  El PC NO esta en la red del dron ({ip}). Familia de esa red: {familia or 'desconocida'}.")

    decir(f"\nPreguntando al dron {ip} su tipo de camara y escuchando {segundos:g} s...")
    dron = Dron(ip, None, registro=registros, espera_tipo=3.0)
    fin = time.time() + segundos
    while time.time() < fin:
        time.sleep(0.25)
    dron.anotar("verificar", f"video={dron.rx_video} confirmaciones={dron.rx_ack} otros={dron.rx_otros}")
    tipo, video, acks, enviados, foto = dron.tipo, dron.rx_video, dron.rx_ack, dron.tx, dron.foto
    dron.cerrar()

    decir(f"Paquetes de control enviados (palancas quietas): {enviados}")
    decir(f"Respuesta con el tipo de camara:                 {'tipo ' + str(tipo) if tipo else 'NO llego'}")
    decir(f"Paquetes de video recibidos del dron:            {video}")
    decir(f"Confirmaciones de control recibidas (8090):      {acks}")
    if foto:
        registros.mkdir(parents=True, exist_ok=True)
        ruta_foto = registros / "foto_desde_el_dron.jpg"
        ruta_foto.write_bytes(foto)
        decir(f"Foto tomada por la camara del dron:              {ruta_foto}")

    decir("")
    if tipo:
        decir("=" * 70)
        decir(f"  CONEXION CONFIRMADA. El dron contesto (tipo de camara {tipo}).")
        decir(f"  Se usaran paquetes de control de {'20' if tipo == 2 else '8'} bytes. Sigue con 3_PRUEBA_HELICES_sin_camara.")
        decir("=" * 70)
        ok = True
    elif video or acks:
        decir("=" * 70)
        decir("  EL DRON RESPONDE, pero no mando su tipo de camara. Se usara el formato de 8 bytes.")
        decir("  Puedes seguir con 3_PRUEBA_HELICES_sin_camara; si no giran, avisale a Manuel.")
        decir("=" * 70)
        ok = True
    else:
        decir("=" * 70)
        decir("  SIN RESPUESTA DEL DRON. No sigas con el despegue todavia.")
        decir("  1. Revisa que el PC este conectado a la red WiFi del dron (no a la de la casa).")
        decir("  2. Cierra la app WiFi_CAM del celular y desconecta el celular de esa red.")
        decir("  3. Apaga y prende el dron, espera 10 s, vuelve a conectar el PC y repite este paso.")
        decir("  4. Si en la ventana de Firewall de Windows sale 'Permitir acceso', dale clic.")
        decir("  Si sigue igual, manda a Manuel la carpeta 'resultados'.")
        decir("=" * 70)
        ok = False
    registros.mkdir(parents=True, exist_ok=True)
    (registros / f"verificacion_{datetime.now():%Y%m%d_%H%M%S}.txt").write_text("\n".join(informe), encoding="utf-8")
    return ok


def main() -> None:
    """Línea de comandos: cada .bat del kit llama a este archivo con un modo (--verificar, --helices...)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default=IP_DRON, help="IP del dron en su propia red WiFi (127.0.0.1 = simulador)")
    ap.add_argument("--formato", choices=["auto", "corto", "largo"], default="auto",
                    help="auto: lo dice el dron al conectar (tipo 1 = 8 bytes, tipo 2 = 20 bytes)")
    ap.add_argument("--extendido", action="store_true", help="igual que --formato largo (compatibilidad)")
    ap.add_argument("--arriba", type=float, default=1.0, help="segundos en el aire antes de bajar")
    ap.add_argument("--pulso", type=float, default=1.0, help="segundos que se sostiene la bandera de despegar")
    ap.add_argument("--toque", type=int, default=PAQUETES_TOQUE,
                    help="paquetes del toque de aterrizar (25 por segundo): más si no aterriza, menos si vuelve a subir")
    ap.add_argument("--subir", type=float, default=0.0, help="segundos extra con la palanca de altura arriba")
    ap.add_argument("--helices-s", type=float, default=2.0, help="segundos con las hélices encendidas (--helices)")
    ap.add_argument("--acelerador", type=int, default=None,
                    help="palanca de altura en --helices: 0 abajo, 128 centro, 255 arriba (menos = pedir menos potencia)")
    ap.add_argument("--trim-roll", type=int, default=None, help="trim de roll (+ derecha); sin dar: el de ajustes.txt")
    ap.add_argument("--trim-pitch", type=int, default=None, help="trim de pitch (+ adelante); sin dar: el de ajustes.txt")
    ap.add_argument("--registros", default=str(KIT / "resultados"), help="carpeta de registros")
    ap.add_argument("--forzar", action="store_true", help="despega aunque el dron no haya contestado")
    ap.add_argument("--archivo-recorrido", default=str(RECORRIDO), help="tramos del recorrido (--recorrido)")
    modo = ap.add_mutually_exclusive_group(required=True)
    modo.add_argument("--verificar", action="store_true")
    modo.add_argument("--despegue", action="store_true")
    modo.add_argument("--recorrido", action="store_true", help="despega, hace recorrido.txt y aterriza (pide SI)")
    modo.add_argument("--aterrizar", action="store_true")
    modo.add_argument("--helices", action="store_true", help="hélices 2 s y se apagan (dron sujeto)")
    modo.add_argument("--apagar", action="store_true", help="parada de emergencia: apaga las hélices")
    modo.add_argument("--prueba", action="store_true", help="palancas quietas 10 s")
    modo.add_argument("--manual", action="store_true")
    modo.add_argument("--serial", help="puerto de la AMB82, p. ej. COM7")
    args = ap.parse_args()
    registros = Path(args.registros)

    if args.verificar:
        verificar(args.ip, 6.0, registros)
        return

    # Formato forzado con --formato, o None para que el dron diga su tipo al conectar.
    extendido = True if (args.extendido or args.formato == "largo") else (False if args.formato == "corto" else None)
    print(f"Conectando con el dron {args.ip}...")
    dron = Dron(args.ip, extendido, args.trim_roll, args.trim_pitch, registro=registros, pulso=args.pulso,
                toque=args.toque)
    time.sleep(0.5)
    print(dron.estado())
    print(f"Trim: pitch {dron.trim_pitch:+d}, roll {dron.trim_roll:+d} (se cambia con extras\\VUELO_5_corregir_deriva)")
    try:
        if args.apagar:
            print("Apagando las helices (parada de emergencia)")
            dron.apagar("apagar_emergencia")
        elif args.helices:
            if not dron.responde() and not args.forzar:
                print("\nEl dron no contesto. Corre primero 2_REVISAR_CONEXION_DRON y arregla la conexion.")
                return
            print("\nREVISA: el dron esta PEGADO con cinta al piso o a algo pesado, las helices libres y nadie a menos de 1 m.")
            if input(f"Escribe SI y presiona Enter para encender las helices {args.helices_s:g} s: ").strip().upper() != "SI":
                print("Cancelado. Las helices no se encendieron.")
                return
            for n in (3, 2, 1):
                print(f"  {n}...")
                time.sleep(1)
            dron.prueba_helices(args.helices_s, args.acelerador)
        elif args.aterrizar:
            print("EMERGENCIA: aterrizaje automatico (usar solo con el dron en el aire)")
            dron.aterrizar("aterrizar_emergencia", forzar=True)
        elif args.despegue or args.recorrido:
            tramos = leer_recorrido(args.archivo_recorrido) if args.recorrido else None
            if tramos:
                print("\nRecorrido (" + Path(args.archivo_recorrido).name + "): " +
                      ", ".join(f"{m} {s:g} s" + (f" ({f})" if MOVIMIENTOS[m][0] else "") for m, s, f in tramos))
            if not dron.responde() and not args.forzar:
                print("\nEl dron no contesto. Corre primero 2_REVISAR_CONEXION_DRON y arregla la conexion.")
                return
            print("\nREVISA: zona despejada de 3 x 3 m, nadie a menos de 2 m y el video del celular grabando.")
            if input("Escribe SI y presiona Enter para despegar (cualquier otra cosa cancela): ").strip().upper() != "SI":
                print("Cancelado. El dron no despego.")
                return
            for n in (3, 2, 1):
                print(f"  {n}...")
                time.sleep(1)
            if tramos:
                dron.recorrido(tramos)
            else:
                dron.vuelo(args.arriba, args.subir)
            # Quien mira el dron confirma: si sigue arriba, otro toque (A); si hay peligro, parada (E).
            while True:
                r = input("\nAterrizo?  Enter = si   A = sigue en el aire (otro toque de aterrizar)   "
                          "E = apagar motores (cae): ").strip().upper()
                if r == "A":
                    dron.aterrizar("aterrizar_manual", forzar=True)
                elif r == "E":
                    dron.apagar("apagar_manual")
                else:
                    dron.anotar("aterrizaje_confirmado")
                    break
        elif args.prueba:
            print("Mandando palancas neutras 10 s (el dron no debe moverse).")
            time.sleep(10)
        elif args.manual:
            while True:
                input("Enter para despegar (Ctrl+C para salir)... ")
                dron.vuelo(args.arriba, args.subir)
        else:
            # Modo --serial: esperaba la orden de la cámara AMB82-mini por USB. Quedó del plan inicial; la detección
            # la hace la webcam del PC (detectar_camara.py).
            import serial  # pyserial

            camara = serial.Serial(args.serial, 115200, timeout=1)
            print(f"Esperando DESPEGAR_DRON en {args.serial}")
            while True:
                linea = camara.readline().decode(errors="ignore").strip()
                if linea.startswith("DESPEGAR_DRON"):
                    print(linea)
                    dron.vuelo(args.arriba, args.subir)
                    camara.reset_input_buffer()  # descarta eventos que llegaron durante el vuelo
    except KeyboardInterrupt:
        print("\nInterrumpido: se detiene el dron")
        dron.detener("interrumpido")
    finally:
        print(f"Paquetes enviados: {dron.tx} | video recibido: {dron.rx_video} | confirmaciones: {dron.rx_ack}")
        dron.cerrar()


if __name__ == "__main__":
    sys.exit(main())
