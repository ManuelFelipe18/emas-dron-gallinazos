"""Corrige la deriva del dron con trim: después de un vuelo se dice hacia dónde se fue y cuánto.

El trim deja las palancas de avance (pitch) y de lado (roll) un poco corridas del centro, igual que los
botones de trim de la app WiFi_CAM. Se guarda en programa/ajustes.txt y lo usan los pasos 3 y 4.
"Adelante" es hacia donde mira la cámara del dron.
"""
from pathlib import Path

AJUSTES = Path(__file__).resolve().parent / "ajustes.txt"
PASO = {"1": 4, "2": 8}  # cuánto se corrige: 1 = se movió poco, 2 = mucho
LIMITE = 120  # tope del trim en cada eje (de -120 a 120)


def leer() -> dict[str, int]:
    v = {"trim_pitch": 0, "trim_roll": 0}
    if AJUSTES.exists():
        for linea in AJUSTES.read_text(encoding="utf-8").splitlines():
            clave, _, valor = linea.partition("=")
            if clave.strip() in v and valor.strip().lstrip("+-").isdigit():
                v[clave.strip()] = int(valor.strip())
    return v


v = leer()
print(f"Trim actual:  adelante/atras (pitch) {v['trim_pitch']:+d}   izquierda/derecha (roll) {v['trim_roll']:+d}\n")
print("En el ultimo vuelo, hacia donde se fue el dron? (adelante = hacia donde mira su camara)")
print("  A = adelante   T = atras   I = izquierda   D = derecha")
print("  Se pueden combinar: AI = adelante y a la izquierda")
print("  N = no se movio (no cambia nada)      0 = volver todo a cero")
dir_ = input("Escribe la letra y Enter: ").strip().upper()
if dir_ == "0":
    v = {"trim_pitch": 0, "trim_roll": 0}
elif dir_ and dir_ != "N" and set(dir_) <= set("ATID"):
    cuanto = input("Cuanto se movio?  1 = poco (menos de 50 cm)   2 = mucho (mas de 50 cm): ").strip()
    paso = PASO.get(cuanto, 4)
    # Se corrige al contrario de la deriva: si se fue hacia adelante, el trim de avance baja (palanca un poco hacia
    # atrás); si se fue a la derecha, el de lado baja.
    if "A" in dir_:
        v["trim_pitch"] -= paso
    if "T" in dir_:
        v["trim_pitch"] += paso
    if "D" in dir_:
        v["trim_roll"] -= paso
    if "I" in dir_:
        v["trim_roll"] += paso
elif dir_ != "N":
    raise SystemExit("No entendi la respuesta; no cambie nada. Vuelve a abrir el archivo.")
for k in v:
    v[k] = max(-LIMITE, min(LIMITE, v[k]))
AJUSTES.write_text(f"trim_pitch={v['trim_pitch']}\ntrim_roll={v['trim_roll']}\n", encoding="utf-8")
print(f"\nTrim guardado: pitch {v['trim_pitch']:+d}, roll {v['trim_roll']:+d}. Se usa en el proximo vuelo (paso 3 o 4).")
