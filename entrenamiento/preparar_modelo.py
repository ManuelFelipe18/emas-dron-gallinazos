"""Entrenamiento del detector de gallinazos que usa la cámara del PC (programa/modelos/gallinazo.pt).

Etapas (cada una guarda su resultado; si el script se corta, al volver a correrlo se salta lo que ya terminó):
  1. descargar(): fotos de iNaturalist con licencia Creative Commons. Positivas: 6.000 de gallinazo negro
     (Coragyps atratus). Negativas: 250 de cada una de 13 aves que se le parecen o que viven en el relleno.
  2. autoetiquetar(): no había un dataset público con cajas de gallinazo, así que las cajas las pone un YOLO11m
     preentrenado en COCO (clase "bird", confianza >= 0,35). Las negativas van sin caja.
  3. fondos_extra(): escenas de COCO sin aves (primero las que tienen personas) y frames propios de la cámara,
     también sin caja, para que el modelo aprenda que una mancha oscura o el cabello no son un gallinazo.
  4. dividir(): train/val/test 80/10/10 por observación, con semilla fija (0).
  5. entrenar(): ajuste fino de un YOLO11 preentrenado, con tope de horas.
  6. Evaluación en test: mAP de las cajas y, sobre todo, precisión y recall por imagen (¿hay gallinazo o no?),
     que es la decisión que dispara el dron, comparada con la línea base "cualquier ave = gallinazo".

Modelo en uso (v2, 29-sep-2026): se entrenó en Google Colab con una GPU T4 usando entrenar_colab.ipynb, que trae
este mismo script, con estos parámetros:
    python preparar_modelo.py --base yolo11s.pt --imgsz 640 --horas 1.0

En test (1.370 imágenes: 558 con gallinazo y 812 sin él), con confianza 0,8: precisión 0,983 y recall 0,814 por
imagen, con 8 falsas alarmas. La línea base de COCO tiene precisión 0,647 (263 falsas alarmas).

Uso local (PREPARAR_MODELO.bat):  python preparar_modelo.py [--n-pos 6000] [--n-neg 250] [--horas 2.5]
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import torch
from ultralytics import YOLO

AQUI = Path(__file__).resolve().parent
# Fuera de OneDrive: son miles de archivos y no deben sincronizarse.
DATOS = Path.home() / "gallinazos_data"
PROGRESO = AQUI / "progreso.log"  # bitácora del avance (ver avisar)

# iNaturalist: observaciones de naturaleza hechas por personas y verificadas por la comunidad.
API = "https://api.inaturalist.org/v1/observations"
CABECERA = {"User-Agent": "EMAS-gallinazos/1.0 (proyecto academico UAM Manizales)"}
# Solo fotos con licencia Creative Commons, que permiten usarlas citando al autor.
LICENCIAS = "cc0,cc-by,cc-by-nc,cc-by-sa,cc-by-nc-sa,cc-by-nd,cc-by-nc-nd"
POSITIVA = "Coragyps atratus"  # gallinazo negro: la única clase del detector
# Aves que comparten el relleno o se parecen en silueta o color. Entran como fondo (sin caja)
# para que el modelo aprenda a no marcarlas; sin ellas, "ave negra" = gallinazo.
NEGATIVAS = [
    "Cathartes aura", "Cathartes burrovianus", "Crotophaga ani", "Crotophaga major",
    "Quiscalus lugubris", "Quiscalus mexicanus", "Molothrus bonariensis", "Bubulcus ibis",
    "Milvago chimachima", "Caracara plancus", "Rupornis magnirostris", "Columba livia",
    "Nannopterum brasilianum",
]
# Clases del dataset COCO en los YOLO preentrenados: 14 = ave, 0 = persona.
COCO_AVE = 14
COCO_PERSONA = 0
COCO_ZIP = "http://images.cocodataset.org/zips/val2017.zip"  # 5.000 fotos de escenas cotidianas
SEMILLA = 0  # misma semilla = mismo reparto y mismo entrenamiento (reproducible)


def avisar(msg: str) -> None:
    """Imprime con la hora y lo guarda en progreso.log, para seguir el avance aunque se cierre la ventana."""
    linea = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(linea, flush=True)
    with PROGRESO.open("a", encoding="utf-8") as f:
        f.write(linea + "\n")


def pedir_json(url: str) -> dict:
    # La API de iNaturalist corta conexiones o responde 429 cuando se le pide seguido: se espera y se reintenta.
    for intento in range(6):
        try:
            return json.load(urlopen(Request(url, headers=CABECERA), timeout=60))
        except OSError as e:
            avisar(f"  iNaturalist no respondió ({e}); reintento en {15 * (intento + 1)} s")
            time.sleep(15 * (intento + 1))
    return json.load(urlopen(Request(url, headers=CABECERA), timeout=60))


def listar_fotos(taxon: str, n: int, fotos_por_obs: int) -> list[dict]:
    """Lista hasta n fotos de una especie en iNaturalist, de 200 en 200 observaciones.

    Solo observaciones "research grade" (la comunidad confirmó la especie) con licencia CC. Pagina por id
    (id_above) y toma como mucho fotos_por_obs fotos de cada observación, para no llenar el dataset con fotos
    casi iguales del mismo animal.
    """
    fotos, id_above = [], 0
    while len(fotos) < n:
        q = urlencode({
            "taxon_name": taxon, "quality_grade": "research", "photos": "true",
            "photo_license": LICENCIAS, "per_page": 200, "order_by": "id", "order": "asc",
            "id_above": id_above,
        })
        resultados = pedir_json(f"{API}?{q}")["results"]
        if not resultados:
            break
        for obs in resultados:
            for p in obs["photos"][:fotos_por_obs]:
                fotos.append({
                    "obs": obs["id"], "foto": p["id"], "taxon": taxon,
                    "url": p["url"].replace("/square.", "/medium."),  # lado mayor 500 px
                    "licencia": p["license_code"], "autor": p["attribution"],
                })
        id_above = resultados[-1]["id"]
        time.sleep(1)  # iNaturalist pide no pasar de 60 solicitudes por minuto
    return fotos[:n]


def bajar(item: dict) -> bool:
    """Descarga una foto. Escribe primero un .part y luego lo renombra: una descarga cortada no deja un JPEG
    dañado.
    """
    destino = DATOS / "images" / f"{item['foto']}.jpg"
    if destino.exists():
        return True
    for _ in range(3):  # miles de descargas: algún corte de red es esperable
        try:
            datos = urlopen(Request(item["url"], headers=CABECERA), timeout=30).read()
        except OSError:
            time.sleep(2)
            continue
        tmp = destino.with_suffix(".part")
        tmp.write_bytes(datos)
        tmp.replace(destino)
        return True
    return False


def descargar(n_pos: int, n_neg: int) -> list[dict]:
    """Etapa 1: lista y descarga las fotos positivas y negativas, 8 descargas en paralelo.

    manifiesto.json guarda cada foto con su observación, autor y licencia; si ya existe, la etapa se salta.
    """
    manifiesto = DATOS / "manifiesto.json"
    if manifiesto.exists():
        return json.loads(manifiesto.read_text(encoding="utf-8"))
    (DATOS / "images").mkdir(parents=True, exist_ok=True)

    avisar(f"Listando {n_pos} fotos de {POSITIVA} en iNaturalist")
    fotos = listar_fotos(POSITIVA, n_pos, fotos_por_obs=2)
    for taxon in NEGATIVAS:
        negativas = listar_fotos(taxon, n_neg, fotos_por_obs=1)
        avisar(f"  negativas {taxon}: {len(negativas)}")
        fotos += negativas

    avisar(f"Descargando {len(fotos)} imágenes a {DATOS}")
    with ThreadPoolExecutor(8) as pool:
        ok = list(pool.map(bajar, fotos))
    fotos = [f for f, bien in zip(fotos, ok) if bien]
    avisar(f"Descargadas {len(fotos)} ({ok.count(False)} fallidas)")
    manifiesto.write_text(json.dumps(fotos, ensure_ascii=False), encoding="utf-8")
    return fotos


def autoetiquetar(fotos: list[dict], conf: float) -> list[dict]:
    """Etapa 2: pone las cajas de las positivas con un detector ya entrenado; las negativas quedan sin caja.

    No encontramos un dataset público con cajas de gallinazo, y dibujar 6.000 cajas a mano no era viable. Como
    cada foto de iNaturalist ya dice qué especie es, basta con que un YOLO11m de COCO encuentre "un ave" en
    ella: esa caja se guarda como "gallinazo" (pseudoetiquetado). Las cajas no se revisaron a mano, así que el
    mAP se mide contra estas mismas pseudoetiquetas.

    Formato YOLO: un .txt por imagen, una línea por caja "clase x_centro y_centro ancho alto", normalizado de 0
    a 1.
    """
    etiquetadas = DATOS / "etiquetadas.json"
    if etiquetadas.exists():
        return json.loads(etiquetadas.read_text(encoding="utf-8"))
    (DATOS / "labels").mkdir(exist_ok=True)
    detector = YOLO("yolo11m.pt")
    positivas = [f for f in fotos if f["taxon"] == POSITIVA]
    avisar(f"Autoetiquetando {len(positivas)} fotos de gallinazo con YOLO11m-COCO (conf ≥ {conf})")

    # Se pasa un .txt y no una lista: con una lista, ultralytics carga todas las imágenes en RAM antes de inferir.
    lista = DATOS / "positivas.txt"
    lista.write_text("\n".join(str(DATOS / "images" / f"{f['foto']}.jpg") for f in positivas), encoding="utf-8")
    cajas = {}
    for i, r in enumerate(detector.predict(str(lista), stream=True, classes=[COCO_AVE], conf=conf, imgsz=512, verbose=False)):
        cajas[Path(r.path).stem] = r.boxes.xywhn.tolist()
        if i % 500 == 0:
            avisar(f"  {i}/{len(positivas)}")

    utiles = []
    for f in fotos:
        clave = str(f["foto"])
        if f["taxon"] == POSITIVA and not cajas.get(clave):
            continue  # el detector no encontró el ave: sin caja fiable, se descarta
        filas = [f"0 {x:.6f} {y:.6f} {w:.6f} {h:.6f}" for x, y, w, h in cajas.get(clave, [])]
        (DATOS / "labels" / f"{clave}.txt").write_text("\n".join(filas), encoding="utf-8")
        utiles.append(f)
    n_pos = sum(f["taxon"] == POSITIVA for f in utiles)
    avisar(f"Dataset: {n_pos} positivas con caja, {len(utiles) - n_pos} negativas (fondo)")
    etiquetadas.write_text(json.dumps(utiles, ensure_ascii=False), encoding="utf-8")
    return utiles


def dividir(fotos: list[dict]) -> Path:
    """Etapa 4: reparte las imágenes en train (80 %), val (10 %) y test (10 %) y escribe gallinazo.yaml.

    El reparto es por observación y no por foto: dos fotos del mismo avistamiento son casi iguales y, si una cae
    en train y la otra en test, el test deja de medir imágenes nuevas (fuga de información). Train sirve para
    aprender, val para elegir la mejor época y test solo para la medición final.
    """
    # Las observaciones de iNaturalist tienen id numérico; los fondos extra, un texto como "coco_000000000139".
    inat = sorted({f["obs"] for f in fotos if isinstance(f["obs"], int)})
    fondos = sorted({f["obs"] for f in fotos if isinstance(f["obs"], str)})
    split_de = {}
    for grupo in (inat, fondos):  # por separado: sumar fondos no reordena el split de iNaturalist
        random.Random(SEMILLA).shuffle(grupo)
        corte1, corte2 = int(0.8 * len(grupo)), int(0.9 * len(grupo))
        split_de |= {o: "train" for o in grupo[:corte1]} | {o: "val" for o in grupo[corte1:corte2]} | {o: "test" for o in grupo[corte2:]}
    for split in ("train", "val", "test"):
        rutas = [str(DATOS / "images" / f"{f['foto']}.jpg") for f in fotos if split_de[f["obs"]] == split]
        (DATOS / f"{split}.txt").write_text("\n".join(rutas), encoding="utf-8")
    # Archivo que le dice a ultralytics dónde están las listas de cada split y cómo se llama la clase 0.
    yaml = DATOS / "gallinazo.yaml"
    yaml.write_text(
        f"path: {DATOS.as_posix()}\ntrain: train.txt\nval: val.txt\ntest: test.txt\nnames:\n  0: gallinazo\n",
        encoding="utf-8",
    )
    return yaml


def fondos_extra(n_coco: int, carpeta_propia: Path | None) -> list[dict]:
    """Etapa 3: fondos sin aves: escenas de COCO (primero las que tienen personas) y frames propios de la cámara.

    Se agregaron en la v2. La v1 solo había visto aves y marcaba como gallinazo cualquier mancha oscura; en una
    prueba marcó el cabello de una persona con confianza 0,52. Una imagen de fondo lleva su .txt de etiquetas
    vacío.
    """
    cache = DATOS / "fondos_extra.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    fuentes = []
    if n_coco:
        carpeta = DATOS / "val2017"
        if not carpeta.exists():
            avisar("Descargando COCO val2017 (~780 MB)")
            zip_coco = DATOS / "val2017.zip"
            with urlopen(COCO_ZIP, timeout=120) as r, zip_coco.open("wb") as f:
                shutil.copyfileobj(r, f)
            zipfile.ZipFile(zip_coco).extractall(DATOS)
            zip_coco.unlink()
        lista = DATOS / "coco.txt"
        lista.write_text("\n".join(str(p) for p in sorted(carpeta.glob("*.jpg"))), encoding="utf-8")
        # Un fondo no puede tener aves: el mismo YOLO11m revisa cada foto y quedan solo las que no tienen ninguna.
        avisar("Filtrando COCO: se descartan las imágenes con aves")
        con_persona, resto = [], []
        for r in YOLO("yolo11m.pt").predict(str(lista), stream=True, classes=[COCO_PERSONA, COCO_AVE], conf=0.25, imgsz=512, verbose=False):
            clases = set(r.boxes.cls.int().tolist())
            if COCO_AVE not in clases:
                (con_persona if COCO_PERSONA in clases else resto).append(Path(r.path))
        random.Random(SEMILLA).shuffle(resto)
        fuentes += [("coco", p) for p in (con_persona + resto)[:n_coco]]
    if carpeta_propia:
        fuentes += [("propia", p) for p in sorted(carpeta_propia.glob("*.jpg"))]

    fondos = []
    for origen, ruta in fuentes:
        clave = f"{origen}_{ruta.stem}"
        shutil.copy2(ruta, DATOS / "images" / f"{clave}.jpg")
        (DATOS / "labels" / f"{clave}.txt").write_text("", encoding="utf-8")
        fondos.append({"obs": clave, "foto": clave, "taxon": f"fondo_{origen}"})
    avisar(f"Fondos extra: {sum(f['taxon'] == 'fondo_coco' for f in fondos)} de COCO, "
           f"{sum(f['taxon'] == 'fondo_propia' for f in fondos)} propios")
    cache.write_text(json.dumps(fondos), encoding="utf-8")
    return fondos


def entrenar(yaml: Path, base: str, imgsz: int, horas: float, gpu: bool) -> Path:
    """Etapa 5: ajuste fino (fine-tuning) de un YOLO11 preentrenado en COCO para la clase gallinazo.

    patience=15 corta el entrenamiento si la métrica de validación no mejora en 15 épocas; batch=-1 deja que
    ultralytics elija el tamaño del lote según la memoria de la GPU. Devuelve best.pt, la mejor época en
    validación.
    """
    modelo = YOLO(base)
    avisar(f"Entrenando {base} a {imgsz} px en {'GPU' if gpu else 'CPU'} con tope de {horas} h")
    # 'time' manda sobre 'epochs': ultralytics ajusta el scheduler al presupuesto de horas.
    modelo.train(
        data=str(yaml), epochs=100, time=horas, patience=15, imgsz=imgsz,
        batch=-1 if gpu else 16, device=0 if gpu else "cpu", workers=4, seed=SEMILLA,
        project=str(AQUI / "entrenamiento"), name="gallinazo", exist_ok=True,
    )
    return AQUI / "entrenamiento" / "gallinazo" / "weights" / "best.pt"


def evaluar_por_imagen(pesos: str, clases: list[int] | None, lista: Path, positivas: set[str],
                       umbrales: tuple[float, ...], imgsz: int) -> dict:
    """Etapa 6: precisión y recall por imagen (¿hay gallinazo o no?), que es la decisión que dispara el dron.

    Se infiere una vez, se guarda la confianza máxima de cada imagen y con eso se cuentan, para cada umbral, los
    aciertos (tp), las falsas alarmas (fp), los gallinazos perdidos (fn) y los descartes correctos (tn).
    - precisión = tp / (tp + fp): de las alarmas, cuántas eran gallinazo.
    - recall = tp / (tp + fn): de los gallinazos, cuántos se detectaron.
    """
    maxima = {}
    for r in YOLO(pesos).predict(str(lista), stream=True, classes=clases, conf=min(umbrales), imgsz=imgsz, verbose=False):
        maxima[Path(r.path).stem] = float(r.boxes.conf.max()) if len(r.boxes) else 0.0
    resultado = {}
    for u in umbrales:
        tp = sum(c >= u and k in positivas for k, c in maxima.items())
        fp = sum(c >= u and k not in positivas for k, c in maxima.items())
        fn = sum(c < u and k in positivas for k, c in maxima.items())
        resultado[str(u)] = {"precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1),
                             "tp": tp, "fp": fp, "fn": fn, "tn": len(maxima) - tp - fp - fn}
    return resultado


def main() -> None:
    """Corre las etapas en orden. Cada una se salta si su resultado ya existe en la carpeta de datos."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-pos", type=int, default=6000, help="fotos de gallinazo a descargar")
    ap.add_argument("--n-neg", type=int, default=250, help="fotos por cada especie negativa")
    ap.add_argument("--horas", type=float, help="tope de entrenamiento (por defecto 1 h en GPU, 2.5 h en CPU)")
    ap.add_argument("--conf-auto", type=float, default=0.35, help="confianza mínima del autoetiquetado")
    ap.add_argument("--negativos-coco", type=int, default=5000, help="imágenes COCO sin aves como fondo (0 = ninguna; val2017 da ~4.800)")
    ap.add_argument("--negativos-propios", type=Path, help="carpeta con frames de la cámara sin gallinazos")
    ap.add_argument("--base", default="yolo11n.pt", help="pesos iniciales: yolo11n.pt (rápido) o yolo11s.pt (más preciso)")
    ap.add_argument("--imgsz", type=int, default=512)
    args = ap.parse_args()

    gpu = torch.cuda.is_available()
    avisar(f"Inicio. GPU: {torch.cuda.get_device_name(0) if gpu else 'no'}")
    fotos = autoetiquetar(descargar(args.n_pos, args.n_neg), args.conf_auto)
    fotos += fondos_extra(args.negativos_coco, args.negativos_propios)
    yaml = dividir(fotos)
    best = entrenar(yaml, args.base, args.imgsz, args.horas or (1.0 if gpu else 2.5), gpu)

    # El mejor modelo se copia a modelos/gallinazo.pt: es el archivo que usan la cámara y la plataforma.
    destino = AQUI / "modelos" / "gallinazo.pt"
    destino.parent.mkdir(exist_ok=True)
    shutil.copy2(best, destino)

    # mAP de las cajas en test: compara las cajas del modelo con las pseudoetiquetas.
    metricas = YOLO(str(destino)).val(data=str(yaml), split="test", imgsz=args.imgsz, verbose=False,
                                           project=str(AQUI / "entrenamiento"), name="test", exist_ok=True)
    positivas = {str(f["foto"]) for f in fotos if f["taxon"] == POSITIVA}
    resumen = {
        "test_cajas": {"mAP50": metricas.box.map50, "mAP50-95": metricas.box.map, "P": metricas.box.mp, "R": metricas.box.mr},
        # Por umbral: define con qué --conf se opera la cámara.
        "test_imagen_modelo": evaluar_por_imagen(str(destino), None, DATOS / "test.txt", positivas, (0.5, 0.8, 0.85), args.imgsz),
        # Línea base: "cualquier ave = gallinazo" con el YOLO11n de COCO sin entrenar.
        "test_imagen_baseline_coco_ave": evaluar_por_imagen("yolo11n.pt", [COCO_AVE], DATOS / "test.txt", positivas, (0.5,), args.imgsz),
        "n_imagenes": {s: len((DATOS / f"{s}.txt").read_text(encoding="utf-8").split("\n")) for s in ("train", "val", "test")},
    }
    (AQUI / "modelos" / "metricas.json").write_text(json.dumps(resumen, indent=2), encoding="utf-8")
    avisar("Métricas en test: " + json.dumps(resumen))
    avisar(f"LISTO. Modelo en {destino}")


if __name__ == "__main__":  # necesario en Windows: los workers del dataloader re-importan el módulo
    main()
