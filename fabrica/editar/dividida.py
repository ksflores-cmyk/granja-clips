"""Pantalla dividida (tarea #16): detecta la facecam, los estorbos y la zona del juego, y arma los dos paneles.

Determinista, sin red ni modelos descargados: la cara sale del clasificador Haar que trae el paquete
`opencv-python-headless` (`cv2.data.haarcascades`); lo demás es numpy sobre unos fotogramas en gris (los mismos de
`encuadre`). Todas las medidas viven en `marca.yml` (clave `dividida`).

`detectar` nunca rompe la toma: ante cualquier problema (sin cv2, lectura fallida, plazo) devuelve `modo: "completa"`
con su motivo y la pantalla completa de la #5 sigue mandando. Las cajas son {x, y, ancho, alto} en píxeles de la
fuente (los estorbos llevan además `tipo`).
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .. import plazo
from . import encuadre

DIVIDIDA, COMPLETA = "dividida", "completa"


# ---------------------------------------------------------------- ajustes e interruptores

def config(marca) -> dict | None:
    return marca.datos.get("dividida")


def ajustes_de(marca) -> dict:
    """Ajustes de `detectar`: `dividida.deteccion` más la proporción del panel del juego (ancho, alto)."""
    cfg = config(marca)
    aj = dict(cfg["deteccion"])
    aj["proporcion_juego"] = [marca.ancho, marca.alto - int(cfg["alto_facecam"])]
    return aj


def estilo(marca) -> str:
    """`dividida.estilo`: "apilada" (Kevin, 30 nov: la cámara entera arriba y TODO el juego abajo, sobre un fondo
    desenfocado) o "panel" (la #16: dos paneles que llenan el cuadro, con el juego recortado)."""
    cfg = config(marca) or {}
    return str(cfg.get("estilo") or "panel")


def activa(marca, ficha: dict | None) -> bool:
    """Interruptores: `dividida.activa` de marca.yml y, por ficha, `reglas.dividida: false`."""
    cfg = config(marca)
    if not cfg or not cfg.get("activa"):
        return False
    return ((ficha or {}).get("reglas") or {}).get("dividida") is not False


# ---------------------------------------------------------------- cajas

def caja(x, y, ancho, alto) -> dict:
    return {"x": int(round(x)), "y": int(round(y)), "ancho": int(round(ancho)), "alto": int(round(alto))}


def _interseca(a: dict, b: dict, margen: float = 0.0) -> bool:
    return (a["x"] < b["x"] + b["ancho"] + margen and b["x"] < a["x"] + a["ancho"] + margen
            and a["y"] < b["y"] + b["alto"] + margen and b["y"] < a["y"] + a["alto"] + margen)


def _dentro(a: dict, b: dict, tol: float = 0.0) -> bool:
    """True si la caja `a` cabe dentro de `b` (con `tol` píxeles de holgura)."""
    return (a["x"] >= b["x"] - tol and a["y"] >= b["y"] - tol
            and a["x"] + a["ancho"] <= b["x"] + b["ancho"] + tol and a["y"] + a["alto"] <= b["y"] + b["alto"] + tol)


def _par(n: float) -> int:
    n = int(round(n))
    return n - n % 2


# ---------------------------------------------------------------- cara (Haar o detector inyectado)

class _SinPlazo(Exception):
    """El chequeo cooperativo del plazo (`plazo.queda`) dice que no hay tiempo: la toma sigue a pantalla completa."""


class SinCv2(Exception):
    """No se puede usar OpenCV: el motivo va en el mensaje."""


def _iou(a: tuple, b: tuple) -> float:
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw, ih = max(0, min(ax1, bx1) - max(a[0], b[0])), max(0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def detector_haar(aj: dict):
    """Detector por omisión: función gris (uint8, alto x ancho) -> [(x, y, ancho, alto)] en sus píxeles.

    Junta varios clasificadores Haar del paquete (`haar.clasificadores`, por omisión sólo el frontal de siempre): el
    frontal falla con caras de lado o con capucha (toma 041, 29 nov), así que se suman el alt2 y el de perfil, también
    en espejo (`:espejo`, para el perfil del otro lado). Las cajas casi iguales de dos clasificadores cuentan una vez."""
    try:
        import cv2
    except ImportError as e:
        raise SinCv2("no se puede importar cv2 (opencv-python-headless)") from e
    h = aj["haar"]
    nombres = list(h.get("clasificadores") or ["frontalface_default"])
    clasificadores = []
    for nombre in nombres:
        base, _, modo = str(nombre).partition(":")
        try:
            ruta = Path(cv2.data.haarcascades) / f"haarcascade_{base}.xml"
            clasificador = cv2.CascadeClassifier(str(ruta))
            if clasificador.empty():
                raise RuntimeError("clasificador vacío")
        except Exception as e:
            raise SinCv2(f"cv2 {getattr(cv2, '__version__', '?')} no trae el clasificador Haar {base}") from e
        clasificadores.append((clasificador, modo == "espejo"))
    fusion = float(h.get("fusion_iou", 0.3))

    def detectar_caras(gris: np.ndarray) -> list[tuple[int, int, int, int]]:
        lado = max(int(aj["min_lado_px"]), int(round(float(h["min_lado"]) * gris.shape[1])))
        ancho = gris.shape[1]
        cajas: list[tuple[int, int, int, int]] = []
        for clasificador, espejo in clasificadores:
            img = gris[:, ::-1].copy() if espejo else gris
            for c in clasificador.detectMultiScale(img, scaleFactor=float(h["escala"]),
                                                   minNeighbors=int(h["vecinos"]), minSize=(lado, lado)):
                x, y, w, hh = (int(v) for v in c)
                if espejo:
                    x = ancho - x - w
                caja_n = (x, y, w, hh)
                if all(_iou(caja_n, otra) < fusion for otra in cajas):
                    cajas.append(caja_n)
        return cajas
    return detectar_caras


def _cara_estable(pila: np.ndarray, detector, aj: dict) -> tuple[tuple | None, str]:
    """((cx, cy, w, h) mediana en píxeles de análisis, motivo). None si no hay cara estable."""
    n, alto, ancho = pila.shape
    k = max(1, min(int(aj["fotogramas_cara"]), n))
    indices = sorted({int(round(i)) for i in np.linspace(0, n - 1, k)})
    cuadros = []
    for i in indices:
        if not plazo.queda(float(aj["plazo_min_cara_s"])):
            raise _SinPlazo("se acabó el plazo buscando la cara")
        gris = np.clip(pila[i], 0, 255).astype(np.uint8)
        cuadros.append([(x + w / 2, y + h / 2, float(w), float(h)) for x, y, w, h in detector(gris)])
    con_cara = sum(1 for c in cuadros if c)
    necesarios = max(1, math.ceil(float(aj["min_fraccion_cara"]) * len(cuadros)))
    if con_cara == 0:
        return None, "no hay ninguna cara en los fotogramas"
    radio = float(aj["max_dispersion"]) * ancho
    mejor, mejor_cuenta = None, 0
    for c in cuadros:
        for cand in c:
            cuenta = sum(1 for otros in cuadros
                         if any(math.hypot(o[0] - cand[0], o[1] - cand[1]) <= radio for o in otros))
            if cuenta > mejor_cuenta:
                mejor, mejor_cuenta = cand, cuenta
    miembros = [o for otros in cuadros for o in otros if math.hypot(o[0] - mejor[0], o[1] - mejor[1]) <= radio]
    if mejor_cuenta < necesarios:
        if con_cara >= necesarios:
            return None, (f"la cara salta de sitio: la posición más repetida sale en {mejor_cuenta} de "
                          f"{len(cuadros)} fotogramas (hacen falta {necesarios})")
        return None, f"cara en {con_cara} de {len(cuadros)} fotogramas (hacen falta {necesarios})"
    med = tuple(float(np.median([m[j] for m in miembros])) for j in range(4))
    dispersion = max(math.hypot(m[0] - med[0], m[1] - med[1]) for m in miembros) / ancho
    if dispersion > float(aj["max_dispersion"]) + 1e-9:
        return None, f"la cara no es estable: dispersión {dispersion:.3f} del ancho"
    union = float(aj.get("union_caras", 0) or 0)
    if union > 0:
        # 30 nov (toma 041): con capucha, Haar ve dos «caras» estables una sobre otra (la de la capucha y la real). Se
        # juntan las cajas estables vecinas para que la cara entera (y no sólo un trozo) quede dentro de la facecam.
        x0, y0 = med[0] - med[2] / 2, med[1] - med[3] / 2
        x1, y1 = med[0] + med[2] / 2, med[1] + med[3] / 2
        lado = max(med[2], med[3])
        vistos = [m for m in miembros]
        for c in cuadros:
            for cand in c:
                if any(cand is v for v in vistos):
                    continue
                if math.hypot(cand[0] - med[0], cand[1] - med[1]) > union * lado:
                    continue
                cuenta = sum(1 for otros in cuadros
                             if any(math.hypot(o[0] - cand[0], o[1] - cand[1]) <= radio for o in otros))
                if cuenta < necesarios:
                    continue
                x0, y0 = min(x0, cand[0] - cand[2] / 2), min(y0, cand[1] - cand[3] / 2)
                x1, y1 = max(x1, cand[0] + cand[2] / 2), max(y1, cand[1] + cand[3] / 2)
        med = ((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0)
    return med, ""


# ---------------------------------------------------------------- caja de la facecam

def _caja_facecam(pila: np.ndarray, cara: tuple, aj: dict) -> tuple[int, int, int, int, str]:
    """(x0, y0, x1, y1, cómo) en píxeles de análisis: de la cara hasta el borde persistente más cercano o, sin él,
    con un factor fijo. Siempre dentro del cuadro."""
    n, alto, ancho = pila.shape
    cx, cy, w, h = cara
    fx0, fy0, fx1, fy1 = cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2
    ex = aj["expansion"]
    bp = aj["borde_persistente"]
    gx = np.abs(np.diff(pila, axis=2, prepend=pila[:, :, :1]))
    gy = np.abs(np.diff(pila, axis=1, prepend=pila[:, :1, :]))
    px = gx.min(axis=0) > float(bp["umbral"])          # borde vertical presente en todos los fotogramas
    py = gy.min(axis=0) > float(bp["umbral"])          # borde horizontal presente en todos los fotogramas
    fracciones = [float(bp["fraccion"])]
    if bp.get("fraccion_segunda"):
        fracciones.append(float(bp["fraccion_segunda"]))   # 30 nov: bordes de poco contraste (facecam sobre la carretera)
    ys, ye = int(max(0, math.floor(fy0))), int(min(alto, math.ceil(fy1)))
    xs, xe = int(max(0, math.floor(fx0))), int(min(ancho, math.ceil(fx1)))
    cuales = []
    frac = fracciones[0]

    def col(c):
        return px[ys:ye, c].mean() >= frac if ye > ys and 0 <= c < ancho else False

    def fila(r):
        return py[r, xs:xe].mean() >= frac if xe > xs and 0 <= r < alto else False

    d_min, d_max, d_fija = float(ex["min"]), float(ex["max"]), float(ex["fija"])
    # lado: (desde, hasta, paso, prueba, posición con el factor fijo, límite del cuadro)
    lados = {
        "der": (int(math.ceil(fx1 + d_min * w)), int(min(ancho - 1, math.floor(fx1 + d_max * w))), 1, col,
                fx1 + d_fija * w, ancho),
        "izq": (int(math.floor(fx0 - d_min * w)), int(max(0, math.ceil(fx0 - d_max * w))), -1, col,
                fx0 - d_fija * w, ancho),
        "aba": (int(math.ceil(fy1 + d_min * h)), int(min(alto - 1, math.floor(fy1 + d_max * h))), 1, fila,
                fy1 + d_fija * h, alto),
        # arriba se empieza un poco DENTRO de la caja de la cara: Haar se pasa por arriba (pelo, capucha) y el borde
        # de la facecam puede caer dentro de su caja (toma 041, 30 nov)
        "arr": (int(math.floor(fy0 + float(ex.get("dentro_arriba", 0)) * h - d_min * h)),
                int(max(0, math.ceil(fy0 - d_max * h))), -1, fila, fy0 - d_fija * h, alto),
    }
    res = {}
    for nombre, (desde, hasta, paso, prueba, fijo, limite) in lados.items():
        hallado = None
        for frac in fracciones:
            if (paso == 1 and desde <= hasta) or (paso == -1 and desde >= hasta):
                for pos in range(desde, hasta + paso, paso):
                    if prueba(pos):
                        hallado = pos
                        break
            if hallado is not None:
                break
        frac = fracciones[0]
        if hallado is not None:        # el borde se queda fuera de la caja: se entra unos píxeles
            res[nombre] = float(hallado - paso * max(1, int(round(float(ex["recorte_borde"]) * ancho))))
            cuales.append(nombre)
        else:
            res[nombre] = float(min(max(fijo, 0), limite))
    x0, x1, y0, y1 = res["izq"], res["der"], res["arr"], res["aba"]
    como = "borde persistente en " + "+".join(cuales) if cuales else "factor fijo"
    return int(x0), int(y0), int(math.ceil(x1)), int(math.ceil(y1)), como


# ---------------------------------------------------------------- estorbos

def _componentes(mascara: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """Componentes conexas (8 vecinos) de una rejilla booleana: [(i0, j0, i1, j1, celdas)] con i columna, j fila."""
    vistas = np.zeros_like(mascara, dtype=bool)
    filas, cols = mascara.shape
    salida = []
    for j in range(filas):
        for i in range(cols):
            if not mascara[j, i] or vistas[j, i]:
                continue
            pila, celdas = [(j, i)], []
            vistas[j, i] = True
            while pila:
                a, b = pila.pop()
                celdas.append((a, b))
                for da in (-1, 0, 1):
                    for db in (-1, 0, 1):
                        a2, b2 = a + da, b + db
                        if 0 <= a2 < filas and 0 <= b2 < cols and mascara[a2, b2] and not vistas[a2, b2]:
                            vistas[a2, b2] = True
                            pila.append((a2, b2))
            js, is_ = [c[0] for c in celdas], [c[1] for c in celdas]
            salida.append((min(is_), min(js), max(is_) + 1, max(js) + 1, len(celdas)))
    return salida


def _estorbos(pila: np.ndarray, facecam: tuple | None, aj: dict) -> list[dict]:
    """Cajas (píxeles de análisis, con `tipo`) de logos y marcos fijos, chat lateral y alertas que aparecen de golpe."""
    n, alto, ancho = pila.shape
    gx = np.abs(np.diff(pila, axis=2, prepend=pila[:, :, :1]))
    gy = np.abs(np.diff(pila, axis=1, prepend=pila[:, :1, :]))
    borde = ((gx + gy) > float(aj["umbral_borde"])).astype(np.float32)
    cols, filas = int(aj["rejilla"][0]), int(aj["rejilla"][1])
    xs = np.linspace(0, ancho, cols + 1).round().astype(int)
    ys = np.linspace(0, alto, filas + 1).round().astype(int)
    dens = np.zeros((n, filas, cols), dtype=np.float32)
    for j in range(filas):
        for i in range(cols):
            dens[:, j, i] = borde[:, ys[j]:ys[j + 1], xs[i]:xs[i + 1]].mean(axis=(1, 2))
    cx = (xs[:-1] + xs[1:]) / 2 / ancho
    cy = (ys[:-1] + ys[1:]) / 2 / alto
    banda, banda_chat = float(aj["banda"]), float(aj["banda_chat"])
    en_banda = ((cx[None, :] < banda) | (cx[None, :] > 1 - banda) | (cy[:, None] < banda) | (cy[:, None] > 1 - banda))
    lateral = np.broadcast_to((cx[None, :] < banda_chat) | (cx[None, :] > 1 - banda_chat), (filas, cols))
    libre = np.ones((filas, cols), dtype=bool)                          # celdas que no son de la facecam
    if facecam is not None:
        x0, y0, x1, y1 = facecam
        for j in range(filas):
            for i in range(cols):
                if xs[i] < x1 and xs[i + 1] > x0 and ys[j] < y1 and ys[j + 1] > y0:
                    libre[j, i] = False
    movimiento = np.abs(np.diff(pila, axis=0)).mean(axis=0)            # (alto, ancho)
    resto = np.zeros((alto, ancho), dtype=bool)
    for j in range(filas):
        for i in range(cols):
            if libre[j, i] and not en_banda[j, i]:
                resto[ys[j]:ys[j + 1], xs[i]:xs[i + 1]] = True
    mov_resto = float(movimiento[resto].mean()) if resto.any() else float(movimiento.mean())
    med, mx, mn = np.median(dens, axis=0), dens.max(axis=0), dens.min(axis=0)
    estatica = (libre & en_banda & (med >= float(aj["densidad_logo"])) & ((mx - mn) <= float(aj["variacion_estatica"])))
    if mov_resto < float(aj["min_movimiento"]):
        estatica[:] = False                       # el juego casi no se mueve: lo fijo no se distingue de él
    chat = libre & lateral & (med >= float(aj["densidad_chat"])) & ~estatica
    visibles = (dens >= (med + float(aj["salto_alerta"]) / 2)[None]).mean(axis=0)
    alerta = (libre & en_banda & (med <= float(aj["densidad_base_alerta"]))
              & ((mx - med) >= float(aj["salto_alerta"])) & (visibles <= float(aj["max_fraccion_alerta"]))
              & (visibles > 0) & ~estatica & ~chat)
    salida = []
    for tipo, mascara, minimo in (("estatico", estatica, 1), ("chat", chat, int(aj["min_celdas_chat"])),
                                  ("alerta", alerta, int(aj["min_celdas_alerta"]))):
        for i0, j0, i1, j1, celdas in _componentes(mascara):
            if celdas >= minimo:
                salida.append({"tipo": tipo, "caja": (int(xs[i0]), int(ys[j0]), int(xs[i1]), int(ys[j1]))})
    return salida


# ---------------------------------------------------------------- zona del juego

def _integral(a: np.ndarray) -> np.ndarray:
    i = np.zeros((a.shape[0] + 1, a.shape[1] + 1), dtype=np.float64)
    i[1:, 1:] = a.cumsum(axis=0).cumsum(axis=1)
    return i


def _suma(i: np.ndarray, ys: np.ndarray, xs: np.ndarray, hh: int, ww: int) -> np.ndarray:
    """Suma de la región hh x ww con esquina en cada (y, x): matriz (len(ys), len(xs))."""
    y0, y1 = ys[:, None], (ys + hh)[:, None]
    x0, x1 = xs[None, :], (xs + ww)[None, :]
    return i[y1, x1] - i[y0, x1] - i[y1, x0] + i[y0, x0]


def _zona_juego(pila: np.ndarray, facecam: tuple, estorbos: list[tuple], aj: dict) -> tuple | None:
    """(x, y, ancho, alto) en píxeles de análisis del recorte con la proporción del panel del juego de mayor acción
    que no toca la facecam y evita los estorbos (si no cabe sin ellos, con castigo por área tapada)."""
    n, alto, ancho = pila.shape
    pw, ph = aj["proporcion_juego"]
    razon = pw / ph
    mov = np.abs(np.diff(pila, axis=0)).sum(axis=0)
    gx = np.abs(np.diff(pila, axis=2, prepend=pila[:, :, :1])).sum(axis=0)
    gy = np.abs(np.diff(pila, axis=1, prepend=pila[:, :1, :])).sum(axis=0)
    bordes = gx + gy
    if float(bordes.sum()) > 0 and float(mov.sum()) > 0:
        bordes = bordes * (float(aj["peso_bordes"]) * float(mov.sum()) / float(bordes.sum()))
    energia = mov + bordes if float(mov.sum()) > 0 else np.zeros_like(mov)
    fx0, fy0, fx1, fy1 = facecam
    energia[max(0, fy0):fy1, max(0, fx0):fx1] = 0
    total = float(energia.sum())
    mascara_f = np.zeros((alto, ancho), dtype=np.float64)
    m = float(aj["margen_facecam"]) * ancho
    mascara_f[int(max(0, fy0 - m)):int(math.ceil(fy1 + m)), int(max(0, fx0 - m)):int(math.ceil(fx1 + m))] = 1
    mascara_e = np.zeros((alto, ancho), dtype=np.float64)
    for x0, y0, x1, y1 in estorbos:
        mascara_e[max(0, y0):y1, max(0, x0):x1] = 1
    i_en, i_f, i_e = _integral(energia), _integral(mascara_f), _integral(mascara_e)
    h_max = min(alto, int(ancho / razon))
    h_min = max(2, int(math.ceil(float(aj["min_alto_juego"]) * alto)))
    if h_max < h_min:
        return None
    mejores: dict[bool, tuple | None] = {False: None, True: None}      # {con_castigo: (puntaje, x, y, w, h)}
    for hh in np.unique(np.linspace(h_max, h_min, int(aj["tamanos_juego"])).astype(int)):
        hh = int(hh)
        ww = min(ancho, int(round(hh * razon)))
        paso = int(aj["paso_juego"])
        ys, xs = np.arange(0, alto - hh + 1, paso), np.arange(0, ancho - ww + 1, paso)
        if len(ys) == 0 or len(xs) == 0:
            continue
        toca_f = _suma(i_f, ys, xs, hh, ww) > 0
        capt = _suma(i_en, ys, xs, hh, ww) / total if total > 0 else np.zeros((len(ys), len(xs)))
        sobre_e = _suma(i_e, ys, xs, hh, ww) / float(hh * ww)
        centro = (np.hypot((xs[None, :] + ww / 2) / ancho - 0.5, (ys[:, None] + hh / 2) / alto - 0.5))
        base = capt + float(aj["peso_tamano"]) * hh / h_max - float(aj["peso_centro"]) * centro
        for castigo, valido, puntaje in ((False, ~toca_f & (sobre_e <= 0), base),
                                         (True, ~toca_f, base - float(aj["peso_estorbo"]) * sobre_e)):
            if not valido.any():
                continue
            p = np.where(valido, puntaje, -np.inf)
            k = int(np.argmax(p))
            j, i = divmod(k, p.shape[1])
            cand = (float(p[j, i]), int(xs[i]), int(ys[j]), ww, hh)
            if mejores[castigo] is None or cand[0] > mejores[castigo][0]:
                mejores[castigo] = cand
    elegido = mejores[False] or mejores[True]
    return None if elegido is None else elegido[1:]


# ---------------------------------------------------------------- detectar

def _a_fuente(c4: tuple, fx: float, fy: float, ancho_v: int, alto_v: int) -> dict:
    """(x0, y0, x1, y1) de análisis -> caja de la fuente, dentro del cuadro."""
    x0, y0 = max(0, int(round(c4[0] * fx))), max(0, int(round(c4[1] * fy)))
    x1, y1 = min(ancho_v, int(round(c4[2] * fx))), min(alto_v, int(round(c4[3] * fy)))
    return caja(x0, y0, x1 - x0, y1 - y0)


def _completa(motivo: str, **extra) -> dict:
    return {"modo": COMPLETA, "motivo": motivo, "cara": None, "facecam": None, "estorbos": [], "juego": None, **extra}


def detectar(ruta, inicio: float, duracion: float, ancho_v: int, alto_v: int, *, ajustes: dict,
             detector=None) -> dict:
    """{"modo": "dividida"|"completa", "motivo", "cara", "facecam", "estorbos", "juego"} en píxeles de la fuente.

    `ajustes`: `dividida.deteccion` de marca.yml más `proporcion_juego` (ver `ajustes_de`). `detector`: función
    gris (uint8, alto x ancho) -> [(x, y, ancho, alto)] en los píxeles de esa imagen; por omisión, Haar de OpenCV.
    Nunca lanza: cualquier fallo devuelve `modo: "completa"` con su motivo.
    """
    try:
        return _detectar(Path(ruta), float(inicio), float(duracion), int(ancho_v), int(alto_v), ajustes, detector)
    except SinCv2 as e:
        return _completa(f"sin OpenCV: {e}")
    except _SinPlazo as e:           # `plazo.SinTiempo` (la alarma dura) NO se traga: sube, como en el resto de la fábrica
        return _completa(f"se acabó el plazo del ciclo ({e})")
    except plazo.SinTiempo:
        raise
    except Exception as e:       # la detección es un extra: jamás debe romper la toma
        return _completa(f"falló la detección ({type(e).__name__}: {e})")


def _detectar(ruta: Path, inicio: float, duracion: float, ancho_v: int, alto_v: int, aj: dict, detector) -> dict:
    if ancho_v <= 0 or alto_v <= 0:
        return _completa(f"fuente con tamaño inválido {ancho_v}x{alto_v}")
    if not plazo.queda(float(aj["plazo_min_s"])):
        return _completa("sin tiempo en el plazo del ciclo para detectar")
    if detector is None:
        detector = detector_haar(aj)
    ancho_an = min(int(aj["ancho_analisis"]), ancho_v)
    pila = encuadre._fotogramas_grises(ruta, inicio, duracion, ancho_v, alto_v, int(aj["fotogramas"]), ancho_an)
    if pila is None:
        return _completa("no se pudieron leer los fotogramas")
    n, alto, ancho = pila.shape
    fx, fy = ancho_v / ancho, alto_v / alto
    cara, motivo = _cara_estable(pila, detector, aj)
    if cara is None:
        return _completa(motivo)
    cx, cy, w, h = cara
    if w * h / (ancho * alto) > float(aj["max_area_cara"]):
        return _completa(f"cara grande ({w * h / (ancho * alto):.1%} del cuadro): no es una facecam",
                         cara=_a_fuente((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), fx, fy, ancho_v, alto_v))
    ce = aj["centro_excluido"]
    if ce["x"][0] <= cx / ancho <= ce["x"][1] and ce["y"][0] <= cy / alto <= ce["y"][1]:
        return _completa("la cara está en el centro del cuadro: no es una facecam",
                         cara=_a_fuente((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), fx, fy, ancho_v, alto_v))
    x0, y0, x1, y1, como = _caja_facecam(pila, cara, aj)
    est = _estorbos(pila, (x0, y0, x1, y1), aj)
    zona = _zona_juego(pila, (x0, y0, x1, y1), [e["caja"] for e in est], aj)
    cara_f = _a_fuente((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), fx, fy, ancho_v, alto_v)
    facecam_f = _a_fuente((x0, y0, x1, y1), fx, fy, ancho_v, alto_v)
    estorbos_f = [{**_a_fuente(e["caja"], fx, fy, ancho_v, alto_v), "tipo": e["tipo"]} for e in est]
    if zona is None:
        return _completa("no cabe un recorte del juego de altura suficiente sin tocar la facecam",
                         cara=cara_f, facecam=facecam_f, estorbos=estorbos_f)
    zx, zy, zw, zh = zona
    pw, ph = aj["proporcion_juego"]
    alto_j = min(alto_v, _par(zh * fy))
    ancho_j = _par(alto_j * pw / ph)
    if ancho_j > ancho_v:
        ancho_j = _par(ancho_v)
        alto_j = _par(ancho_j * ph / pw)
    x_j = int(min(max(round((zx + zw / 2) * fx - ancho_j / 2), 0), ancho_v - ancho_j)) // 2 * 2
    y_j = int(min(max(round((zy + zh / 2) * fy - alto_j / 2), 0), alto_v - alto_j)) // 2 * 2
    juego = caja(x_j, y_j, ancho_j, alto_j)
    if _interseca(juego, facecam_f):
        return _completa("el recorte del juego tocaría la facecam tras redondear",
                         cara=cara_f, facecam=facecam_f, estorbos=estorbos_f)
    return {"modo": DIVIDIDA, "motivo": f"facecam por {como}; {len(estorbos_f)} estorbos", "cara": cara_f,
            "facecam": facecam_f, "estorbos": estorbos_f, "juego": juego}


# ---------------------------------------------------------------- paneles (geometría de la salida)

def _recorte(x, y, w, h, destino: dict) -> dict:
    """Recorte de la fuente (pares) que cubre `destino`: escala = la de cubrir, como en `encuadre.escala_cubrir`."""
    w, h = max(2, _par(w)), max(2, _par(h))
    esc = encuadre.escala_cubrir(w, h, destino["ancho"], destino["alto"])
    return {"x": int(x), "y": int(y), "ancho": w, "alto": h, "escala": round(esc, 6)}


def paneles(marca, det: dict, ancho_v: int, alto_v: int) -> dict:
    """{"paneles": [facecam, juego], "cara": caja de la cara en el cuadro}. ValueError con el motivo si no se puede."""
    cfg = config(marca)
    alto_f = int(cfg["alto_facecam"])
    dest_f = {"x": 0, "y": 0, "ancho": marca.ancho, "alto": alto_f}
    dest_j = {"x": 0, "y": alto_f, "ancho": marca.ancho, "alto": marca.alto - alto_f}
    cara, fc, juego = det["cara"], det["facecam"], det["juego"]
    if not (cara and fc and juego):
        raise ValueError("la detección no trae cara, facecam y juego")
    pc = cfg.get("panel_camara")
    if pc:
        return _paneles_contener(marca, cfg, pc, cara, fc, juego, dest_f, dest_j, ancho_v, alto_v)
    # Panel de la facecam: el recorte más grande con la proporción del panel que cabe en la caja; si la cara con su
    # holgura no cabe así, crece alrededor de la cara (dentro del cuadro).
    asp = dest_f["ancho"] / dest_f["alto"]
    if fc["ancho"] / fc["alto"] >= asp:
        h0, w0 = fc["alto"], fc["alto"] * asp
    else:
        w0, h0 = fc["ancho"], fc["ancho"] / asp
    hol = float(cfg["holgura_cara"])
    cara_h, cara_w = cara["alto"] * (1 + 2 * hol), cara["ancho"] * (1 + 2 * hol)
    h_nec = max(cara_h / float(cfg["max_cara_panel"]), cara_w / asp / float(cfg["max_cara_panel"]))
    h = max(h0, h_nec)
    w = h * asp
    if w > ancho_v or h > alto_v:
        raise ValueError("la cara no cabe entera en un panel de facecam dentro del cuadro de la fuente")
    ccx, ccy = cara["x"] + cara["ancho"] / 2, cara["y"] + cara["alto"] / 2
    x0 = min(max(ccx - w / 2, 0), ancho_v - w)
    y0 = min(max(ccy - float(cfg["cara_centro_y"]) * h, 0), alto_v - h)
    candidatos = []
    if w <= fc["ancho"] and h <= fc["alto"]:        # cabe en la caja: lo primero es que el recorte no salga de ella
        candidatos.append((min(max(x0, fc["x"]), fc["x"] + fc["ancho"] - w),
                           min(max(y0, fc["y"]), fc["y"] + fc["alto"] - h)))
    candidatos.append((x0, y0))                      # si no, centrado en la cara y dentro del cuadro

    def entera(r: dict) -> bool:
        return (cara["x"] - cara["ancho"] * hol >= r["x"] and cara["y"] - cara["alto"] * hol >= r["y"]
                and cara["x"] + cara["ancho"] * (1 + hol) <= r["x"] + r["ancho"]
                and cara["y"] + cara["alto"] * (1 + hol) <= r["y"] + r["alto"])
    rf = None
    for cx_, cy_ in candidatos:
        prueba = _recorte(int(round(cx_)) // 2 * 2, int(round(cy_)) // 2 * 2, w, h, dest_f)
        prueba["x"] = min(prueba["x"], ancho_v - prueba["ancho"])
        prueba["y"] = min(prueba["y"], alto_v - prueba["alto"])
        if entera(prueba):
            rf = prueba
            break
    if rf is None:
        raise ValueError("la cara no queda entera (con su holgura) dentro del panel de la facecam")
    esc = rf["escala"]
    cara_cuadro = caja((cara["x"] - rf["x"]) * esc, (cara["y"] - rf["y"]) * esc,
                       cara["ancho"] * esc, cara["alto"] * esc)
    if rf["escala"] > float(cfg["max_escala_facecam"]):
        raise ValueError(f"facecam muy chica: escala {rf['escala']:.2f} > {float(cfg['max_escala_facecam']):g}")
    rj = _recorte(juego["x"], juego["y"], juego["ancho"], juego["alto"], dest_j)
    if rj["x"] + rj["ancho"] > ancho_v or rj["y"] + rj["alto"] > alto_v:
        raise ValueError("el recorte del juego se sale de la fuente")
    return {"paneles": [{"nombre": "facecam", "recorte": rf, "destino": dest_f},
                        {"nombre": "juego", "recorte": rj, "destino": dest_j}],
            "cara": cara_cuadro}


# ---------------------------------------------------------------- apilada (Kevin, 30 nov 2026)
#
# «La cámara del streamer siempre tiene que cortarse y ponerse arriba, y el gameplay abajo: que se vea toda la cara y
# todo el gameplay». La cámara (la caja de la facecam, entera) va centrada arriba y apoyada sobre el juego; el juego es
# el cuadro ENTERO de la fuente a todo el ancho; detrás, una copia del juego desenfocada y oscurecida. La cámara que
# trae el juego se desenfoca dentro del panel del juego para que la cara no se vea dos veces.

def _par_abajo(n: float) -> int:
    n = int(math.floor(n))
    return n - n % 2


def cfg_apilada(marca) -> dict:
    return dict(config(marca)["apilada"])


def juego_apilada(marca, ancho_v: int, alto_v: int) -> dict:
    """Panel del juego: todo el cuadro de la fuente a todo el ancho, con el borde de abajo en
    `apilada.borde_inferior_juego`. Una fuente más alta que `apilada.max_alto_juego` (vertical o 4:3 muy alta) se
    recorta al centro en alto, nunca en ancho."""
    a = cfg_apilada(marca)
    W = marca.ancho
    rec_w, rec_h, y0 = int(ancho_v) - int(ancho_v) % 2, int(alto_v) - int(alto_v) % 2, 0
    hj = _par(W * rec_h / rec_w)
    tope = _par(float(a["max_alto_juego"]))
    if hj > tope:
        hj = tope
        rec_h = _par(rec_w * hj / W)
        y0 = _par_abajo((alto_v - rec_h) / 2)
    yj = _par_abajo(float(a["borde_inferior_juego"]) - hj)
    return {"nombre": "juego",
            "recorte": {"x": 0, "y": y0, "ancho": rec_w, "alto": rec_h, "escala": W / rec_w},
            "destino": {"x": 0, "y": yj, "ancho": W, "alto": hj}}


def paneles_apilada(marca, det: dict, ancho_v: int, alto_v: int, *, y_min: float, reserva_dialogo: float = 0.0,
                    bandas: list[dict] | None = None) -> dict:
    """Geometría de la disposición apilada. `y_min`: la cámara no sube de aquí (bajo la fila y la mosca).
    `reserva_dialogo`: alto del bloque de diálogo más alto de la toma, que apoya su borde de abajo sobre el juego;
    `bandas`: cajas del cuadro (cabecera, aviso) que la cara no debe tocar. Si la cara toca el diálogo o una banda, la
    cámara se encoge y se aparta; ValueError con el motivo si así no cabe."""
    cfg, a = config(marca), cfg_apilada(marca)
    cara, fc = det.get("cara"), det.get("facecam")
    if not (cara and fc):
        raise ValueError("la detección no trae cara y facecam")
    W = marca.ancho
    juego = juego_apilada(marca, ancho_v, alto_v)
    yj = juego["destino"]["y"]
    x0, y0 = _par(fc["x"]), _par(fc["y"])
    rw = max(2, min(_par(fc["ancho"]), ancho_v - x0) // 2 * 2)
    rh = max(2, min(_par(fc["alto"]), alto_v - y0) // 2 * 2)
    rec_f = {"x": x0, "y": y0, "ancho": rw, "alto": rh}
    if not _dentro(cara, rec_f, tol=2):
        # Haar se pasa de la facecam (pelo, capucha: toma 041): si casi toda la caja de la cara cae dentro, lo de
        # fuera no es cara; se recorta al borde de la facecam
        cx0, cy0 = max(cara["x"], x0), max(cara["y"], y0)
        cx1, cy1 = min(cara["x"] + cara["ancho"], x0 + rw), min(cara["y"] + cara["alto"], y0 + rh)
        dentro = max(0, cx1 - cx0) * max(0, cy1 - cy0) / max(1.0, float(cara["ancho"]) * float(cara["alto"]))
        if dentro < float(a["min_cara_dentro"]):
            raise ValueError(f"la cara no queda entera dentro de la caja de la facecam ({dentro:.0%} dentro)")
        cara = caja(cx0, cy0, cx1 - cx0, cy1 - cy0)
    margen = float(cfg["margen_cara"])
    hueco = float(a["hueco_dialogo"])
    sep = float(a["separacion"])

    def encajar(arriba: float, abajo: float):
        alto_zona = abajo - arriba
        if alto_zona < float(a["min_alto_facecam"]):
            raise ValueError(f"no queda sitio para la cámara: {alto_zona:.0f} px de alto (mínimo {a['min_alto_facecam']})")
        s = min(float(a["ancho_max_facecam"]) / rw, alto_zona / rh, float(cfg["max_escala_facecam"]))
        dw, dh = _par(rw * s), _par(rh * s)
        dest = {"x": _par_abajo((W - dw) / 2), "y": _par_abajo(abajo - dh), "ancho": dw, "alto": dh}
        cara_c = caja(dest["x"] + (cara["x"] - x0) * s, dest["y"] + (cara["y"] - y0) * s,
                      cara["ancho"] * s, cara["alto"] * s)
        return s, dest, cara_c

    arriba, abajo = float(y_min), yj - sep
    s, dest, cara_c = encajar(arriba, abajo)
    franja_dialogo = None
    if reserva_dialogo > 0:
        franja_dialogo = caja(0, yj - hueco - reserva_dialogo, W, reserva_dialogo)
        if _interseca(cara_c, franja_dialogo, margen):
            abajo = franja_dialogo["y"] - margen
            s, dest, cara_c = encajar(arriba, abajo)
    for banda in bandas or []:
        if _interseca(cara_c, banda, margen):
            arriba = max(arriba, banda["y"] + banda["alto"] + margen)
            s, dest, cara_c = encajar(arriba, abajo)
    if any(_interseca(cara_c, b, margen) for b in (bandas or [])) or (
            franja_dialogo is not None and _interseca(cara_c, franja_dialogo, margen)):
        raise ValueError("la cara no queda libre de la cabecera y del diálogo")
    sj = juego["recorte"]["escala"]
    rj = juego["recorte"]
    tapar = []
    t = a.get("tapar_facecam_en_juego") or {}
    if t:
        tx0 = max(0.0, (fc["x"] - rj["x"]) * sj)
        ty0 = max(0.0, (fc["y"] - rj["y"]) * sj)
        tx1 = min(float(W), (fc["x"] + fc["ancho"] - rj["x"]) * sj)
        ty1 = min(float(juego["destino"]["alto"]), (fc["y"] + fc["alto"] - rj["y"]) * sj)
        if tx1 - tx0 >= 8 and ty1 - ty0 >= 8:
            tapar.append({"x": _par_abajo(tx0), "y": _par_abajo(ty0),
                          "ancho": _par_abajo(tx1 - _par_abajo(tx0)), "alto": _par_abajo(ty1 - _par_abajo(ty0)),
                          "desenfoque": int(t["desenfoque"]), "pasadas": int(t["pasadas"])})
    return {"estilo": "apilada",
            "paneles": [{"nombre": "facecam", "recorte": {**rec_f, "escala": s}, "destino": dest}, juego],
            "cara": cara_c, "cara_fuente": cara, "tapar": tapar, "fondo": dict(a["fondo"]),
            "borde_dialogo": _par_abajo(yj - hueco)}


def accion_apilada(geo: dict) -> dict:
    """Zona de acción de la apilada (en el formato de `placas.problemas_capas`): todo el panel del juego."""
    d = {p["nombre"]: p for p in geo["paneles"]}["juego"]["destino"]
    return {"x0": d["x"], "y0": d["y"], "x1": d["x"] + d["ancho"], "y1": d["y"] + d["alto"]}


def es_apilada(geo: dict) -> bool:
    return (geo or {}).get("estilo") == "apilada"


# ---------------------------------------------------------------- titulada (Kevin, 3 dic 2026)
#
# «Me gusta la propuesta nueva para los videos sin cámara»: sin facecam, el mismo 30/70 que con cámara. Arriba, el
# título en papel (la fila, la cabecera con el gancho todo el clip y la mosca, en su sitio de siempre); abajo, el juego
# a alto completo y sólo recortado de los lados (zoom ~1,24 en vez del 1,78 del 9:16).

def sin_camara(marca) -> str:
    """Qué sale cuando no hay facecam: «titulada» (título arriba, juego abajo) o «completa» (el 9:16 de antes)."""
    cfg = config(marca) or {}
    return str(cfg.get("sin_camara", "completa"))


def es_titulada(geo: dict) -> bool:
    return (geo or {}).get("estilo") == "titulada"


def paneles_titulada(marca, ruta, inicio: float, duracion: float, ancho_v: int, alto_v: int) -> dict:
    """{"paneles": [juego], "titulo": {"alto", "color"}}: el recorte del juego con la proporción del panel de abajo,
    a alto completo, donde está la acción (sin paneo: el panel va fijo, como el de la dividida)."""
    cfg = config(marca)
    alto_t = int(cfg["alto_facecam"])
    dest_j = {"x": 0, "y": alto_t, "ancho": marca.ancho, "alto": marca.alto - alto_t}
    ajustes = {**marca.pc["recorte"], "paneo": {**(marca.pc["recorte"].get("paneo") or {}), "activo": False}}
    r = encuadre.elegir_recorte(ruta, inicio, duracion, ancho_v, alto_v, dest_j["ancho"], dest_j["alto"],
                                ajustes=ajustes)
    rj = _recorte(r["x"], r["y"], r["ancho"], r["alto"], dest_j)
    rj["x"] = min(rj["x"], (ancho_v - rj["ancho"]) // 2 * 2)
    if rj["y"] + rj["alto"] > alto_v or rj["x"] < 0:
        raise ValueError("el recorte del juego se sale de la fuente")
    return {"paneles": [{"nombre": "juego", "recorte": rj, "destino": dest_j}],
            "titulo": {"alto": alto_t, "color": marca.datos["colores"]["papel"]}}


def problemas_titulada(geo: dict, marca, ancho_v: int, alto_v: int) -> list[str]:
    """Reglas de la titulada: el título arriba con el alto de la cámara; abajo un solo panel, el juego, a todo lo ancho
    hasta el final del cuadro, recortado a alto completo de la fuente (sólo de los lados) y sin deformar."""
    malas = []
    try:
        alto_t = int(config(marca)["alto_facecam"])
        if int((geo.get("titulo") or {}).get("alto", -1)) != alto_t:
            malas.append(f"el título debe medir {alto_t} px de alto")
        ps = geo["paneles"]
        if len(ps) != 1 or ps[0].get("nombre") != "juego":
            return malas + ["la titulada lleva un solo panel, el del juego"]
        r, d = ps[0]["recorte"], ps[0]["destino"]
        if d != {"x": 0, "y": alto_t, "ancho": marca.ancho, "alto": marca.alto - alto_t}:
            malas.append(f"el juego debe ir de y={alto_t} al final del cuadro, a todo lo ancho ({d})")
        x0, y0, w, h, esc = (float(r[k]) for k in ("x", "y", "ancho", "alto", "escala"))
        if h < alto_v - 2:
            malas.append(f"el juego no va a alto completo ({h:g} de {alto_v}): sólo se recorta de los lados")
        if abs(w * esc - float(d["ancho"])) > 2 * esc or abs(h * esc - float(d["alto"])) > 2 * esc:
            malas.append("el recorte del juego no llena su panel sin deformar")
        if x0 < 0 or y0 < 0 or x0 + w > ancho_v or y0 + h > alto_v:
            malas.append(f"el recorte del juego se sale de la fuente {ancho_v}x{alto_v}")
    except (KeyError, TypeError, ValueError) as e:
        malas.append(f"titulada mal formada ({type(e).__name__}: {e})")
    return malas


def problemas_apilada(geo: dict, marca, ancho_v: int, alto_v: int) -> list[str]:
    """La cámara entera arriba y TODO el juego abajo: ninguno se sale del cuadro ni de la fuente, no se tocan, la
    cámara va encima del juego, los dos a escala uniforme (sin deformar ni recortar la cámara) y el juego a todo el
    ancho de la fuente."""
    malas = []
    try:
        cfg, a = config(marca), cfg_apilada(marca)
        ps = {p["nombre"]: p for p in geo["paneles"]}
        pf, pj = ps["facecam"], ps["juego"]
        for p in (pf, pj):
            d, r = p["destino"], p["recorte"]
            dx, dy, dw, dh = (float(d[k]) for k in ("x", "y", "ancho", "alto"))
            x0, y0, w, h, esc = (float(r[k]) for k in ("x", "y", "ancho", "alto", "escala"))
            if dx < 0 or dy < 0 or dx + dw > marca.ancho or dy + dh > marca.alto:
                malas.append(f"el panel {p['nombre']} se sale del cuadro ({d})")
            if abs(w * esc - dw) > 2 + esc or abs(h * esc - dh) > 2 + esc:
                malas.append(f"el panel {p['nombre']} no está a escala uniforme (se deforma)")
            if x0 < 0 or y0 < 0 or x0 + w > ancho_v or y0 + h > alto_v:
                malas.append(f"el recorte del panel {p['nombre']} se sale de la fuente {ancho_v}x{alto_v}")
        df, dj = pf["destino"], pj["destino"]
        if float(df["y"]) + float(df["alto"]) > float(dj["y"]) + 1e-6:
            malas.append("la cámara no va encima del juego (se tocan o va debajo)")
        rj = pj["recorte"]
        if float(rj["x"]) != 0 or abs(float(rj["ancho"]) - (ancho_v - ancho_v % 2)) > 1e-6:
            malas.append("el juego no va entero: su recorte no ocupa todo el ancho de la fuente")
        if float(dj["ancho"]) != marca.ancho:
            malas.append("el juego no ocupa todo el ancho del cuadro")
        seg = marca.pc["zona_segura"]
        if float(dj["y"]) + float(dj["alto"]) > float(seg["y1"]) + 1e-6:
            malas.append("el juego entra en la franja de las apps (abajo)")
        if float(df["y"]) < float(seg["y0"]) - 1e-6:
            malas.append("la cámara entra en la franja de las apps (arriba)")
        if float(pf["recorte"]["escala"]) > float(cfg["max_escala_facecam"]) + 1e-6:
            malas.append(f"la cámara se amplía a escala {float(pf['recorte']['escala']):.2f} y el tope es "
                         f"{float(cfg['max_escala_facecam']):g}")
        if float(df["alto"]) < float(a["min_alto_facecam"]) - 2:
            malas.append(f"la cámara mide {df['alto']} px de alto (mínimo {a['min_alto_facecam']})")
    except (KeyError, TypeError, ValueError) as e:
        malas.append(f"paneles mal formados ({type(e).__name__}: {e})")
    return malas


def _vertical_en_caja(ry: float, rh: float, cara: dict, fc: dict, alto_v: int) -> float:
    """Si la caja de la facecam deja meter el recorte sin cortar la cara, el recorte no sale por arriba ni por abajo de
    ella (no se cuela el juego bajo la barbilla); si no cabe, se queda como estaba."""
    lo, hi = max(0.0, float(fc["y"])), min(float(alto_v), float(fc["y"] + fc["alto"]))
    if hi - lo < rh:
        return ry
    y = min(max(ry, lo), hi - rh)
    if cara["y"] >= y - 1 and cara["y"] + cara["alto"] <= y + rh + 1:
        return y
    return ry


def _paneles_contener(marca, cfg: dict, pc: dict, cara: dict, fc: dict, juego: dict, dest_f: dict, dest_j: dict,
                      ancho_v: int, alto_v: int) -> dict:
    """Panel de la cámara recortado a la cara (Kevin, 3 dic: «lo más cerca posible, y cortar la parte de arriba y abajo
    de la cámara; que aproveche el espacio hasta el tope»).

    La caja de la facecam que da la detección no es fiable (a veces se come el minimapa, el chat o la barra de abajo),
    así que el recorte se mide con la cara: la cara ocupa `panel_camara.cara_alto_panel` del alto del panel y el ancho
    no pasa de `panel_camara.ancho_caras` anchos de cara (así no mete juego por los lados). Si con eso el recorte llena
    el panel a lo ancho, va a todo el ancho; si la cámara es angosta y llenar cortaría la cara, va lo más grande
    posible con la cara entera y los lados con ella misma desenfocada (`panel_camara.relleno`).
    El juego nunca toca ni la caja de la facecam ni el recorte de la cámara."""
    W, alto_f = dest_f["ancho"], dest_f["alto"]
    asp = W / alto_f
    cx0, cy0 = max(float(cara["x"]), 0.0), max(float(cara["y"]), 0.0)
    cx1, cy1 = min(float(cara["x"] + cara["ancho"]), ancho_v), min(float(cara["y"] + cara["alto"]), alto_v)
    if cx1 - cx0 < 8 or cy1 - cy0 < 8:
        raise ValueError("la cara no queda dentro del cuadro")
    cara = caja(cx0, cy0, cx1 - cx0, cy1 - cy0)
    cw, ch = cara["ancho"], cara["alto"]
    hol = float(pc["min_holgura"])
    h_min = ch * (1 + 2 * hol)                                   # la cara entera con su aire mínimo
    # de lado se confía en la caja de la facecam (sus bordes izquierdo y derecho suelen ser buenos; el de abajo no)
    ccx, ccy = cara["x"] + cw / 2, cara["y"] + ch / 2
    if fc["x"] <= ccx <= fc["x"] + fc["ancho"]:
        lx0, lx1 = max(0.0, float(fc["x"])), min(float(ancho_v), float(fc["x"] + fc["ancho"]))
    else:
        lx0, lx1 = 0.0, float(ancho_v)
    w_max = min(lx1 - lx0, float(pc["ancho_caras"]) * cw)
    h_obj = cw / float(pc["cara_alto_panel"])                    # lo más cerca posible: la cara ocupa esto del alto
    if w_max >= h_min * asp - 1:                                 # llena el panel recortando arriba y abajo
        h = max(h_min, min(h_obj, w_max / asp))
    else:                                                        # cámara angosta: la cara entera, lo más grande posible
        h = h_min
    h = max(h, alto_f / float(pc["max_escala"]))
    h = min(h, float(alto_v))
    w = min(h * asp, w_max)
    e = alto_f / h
    if e > float(cfg["max_escala_facecam"]) + 1e-9:
        raise ValueError(f"facecam muy chica: escala {e:.2f} > {float(cfg['max_escala_facecam']):g}")
    if w * e >= float(pc["llenar_desde"]) * W and w < h * asp:
        # casi llena: se estira hasta llenar saliendo un poco de los bordes de la caja (sin franjas finas a los lados)
        extra = min(h * asp - w, float(pc["sobra_lados"]) * (lx1 - lx0))
        ancho0 = lx1 - lx0
        lx0, lx1 = max(0.0, lx0 - extra), min(float(ancho_v), lx1 + extra)
        w = min(h * asp, lx1 - lx0, ancho0 + extra)
    rw, rh = max(2, int(w) // 2 * 2), max(2, int(h) // 2 * 2)
    rx = min(max(ccx - rw / 2, lx0), lx1 - rw)
    rx = min(max(rx, 0.0), ancho_v - rw)
    ry = min(max(ccy - float(cfg["cara_centro_y"]) * rh, 0.0), alto_v - rh)
    ry = _vertical_en_caja(ry, rh, cara, fc, alto_v)
    rx, ry = _par_abajo(rx), _par_abajo(ry)
    e = alto_f / rh
    if W * 0.97 <= rw * e < W and (W / rw) * ch * (1 + hol) <= alto_f + 1e-6:
        e = W / rw                                               # le falta un pelo: se amplía hasta llenar
        rh = max(2, int(alto_f / e) // 2 * 2)
        ry = min(max(ccy - float(cfg["cara_centro_y"]) * rh, 0.0), alto_v - rh)
        ry = _par_abajo(_vertical_en_caja(ry, rh, cara, fc, alto_v))
        e = alto_f / rh
    dw = min(W, _par(rw * e))
    if dw >= W - 4:                                              # llena el panel
        rw = min(rw, max(2, int(math.ceil(W / e / 2)) * 2))      # el ancho justo, en par y sin quedarse corto
        e = max(alto_f / rh, W / rw)
        rh = min(int(math.ceil(alto_f / e / 2)) * 2, alto_v - ry)
        rf = {"x": rx, "y": ry, "ancho": rw, "alto": rh, "escala": e}
        panel_f = {"nombre": "facecam", "recorte": rf, "destino": dict(dest_f), "modo": "cubrir"}
        cara_cuadro = caja((cara["x"] - rf["x"]) * e, (cara["y"] - rf["y"]) * e, cw * e, ch * e)
    else:                                                        # angosta: centrada, los lados con ella desenfocada
        dest = {"x": _par_abajo((W - dw) / 2), "y": 0, "ancho": dw, "alto": alto_f}
        rf = {"x": rx, "y": ry, "ancho": rw, "alto": rh, "escala": e}
        panel_f = {"nombre": "facecam", "recorte": rf, "destino": dest, "modo": "contener",
                   "marco": dict(dest_f), "relleno": dict(pc["relleno"])}
        cara_cuadro = caja(dest["x"] + (cara["x"] - rx) * e, (cara["y"] - ry) * e, cw * e, ch * e)
    rj = _recorte(juego["x"], juego["y"], juego["ancho"], juego["alto"], dest_j)
    if rj["x"] + rj["ancho"] > ancho_v or rj["y"] + rj["alto"] > alto_v:
        raise ValueError("el recorte del juego se sale de la fuente")
    rec_cam = {k: rf[k] for k in ("x", "y", "ancho", "alto")}
    if _interseca(rj, fc) or _interseca(rj, rec_cam):
        # correr el juego de lado (alto completo) para que no toque la cámara; si no se puede, no hay división
        libres = []
        for a, b in ((0, min(fc["x"], rec_cam["x"])),
                     (max(fc["x"] + fc["ancho"], rec_cam["x"] + rec_cam["ancho"]), ancho_v)):
            if b - a >= rj["ancho"]:
                libres.append((a, b))
        if not libres:
            raise ValueError("el juego no cabe a alto completo sin tocar la cámara")
        centro = rj["x"] + rj["ancho"] / 2
        mejor = None
        for a, b in libres:
            x = min(max(centro - rj["ancho"] / 2, a), b - rj["ancho"])
            x = _par_abajo(x)
            if mejor is None or abs(x - rj["x"]) < abs(mejor - rj["x"]):
                mejor = x
        rj = {**rj, "x": mejor}
    return {"paneles": [panel_f, {"nombre": "juego", "recorte": rj, "destino": dest_j}], "cara": cara_cuadro,
            "cara_fuente": cara}


def problemas_placas(capas: list[dict], cara: dict, marca) -> list[str]:
    """Placas (capas del plan) que tocan la cara con su margen: lista de motivos (vacía si ninguna la toca)."""
    margen = float(config(marca)["margen_cara"])
    malas = []
    for c in capas:
        b = {"x": float(c["x"]), "y": float(c["y"]), "ancho": float(c["ancho"]), "alto": float(c["alto"])}
        if _interseca(b, {k: float(v) for k, v in cara.items()}, margen):
            malas.append(f"{c.get('tipo')} toca la cara")
    return malas


# ---------------------------------------------------------------- comprobaciones del plan (las usa la puerta)

def problemas_paneles(geo: dict, marca, ancho_v: int, alto_v: int) -> list[str]:
    """Paneles que cubren el cuadro entero sin huecos ni solapes y recortes que cubren su destino dentro de la fuente."""
    ps = geo.get("paneles")
    if es_titulada(geo):
        return problemas_titulada(geo, marca, ancho_v, alto_v)
    if not isinstance(ps, list) or len(ps) < 2:
        return [f"el plan no trae los paneles: {ps}"]
    if es_apilada(geo):
        return problemas_apilada(geo, marca, ancho_v, alto_v)
    malas = []
    try:
        orden = sorted(ps, key=lambda p: float((p.get("marco") or p["destino"])["y"]))
        y = 0.0
        for p in orden:
            d, r = p.get("marco") or p["destino"], p["recorte"]
            if p.get("modo") == "contener":
                dd = p["destino"]
                if not _dentro(dd, d, tol=0):
                    malas.append(f"la cámara contenida se sale de su panel ({dd})")
                x0, y0, w, h, esc = (float(r[k]) for k in ("x", "y", "ancho", "alto", "escala"))
                if abs(w * esc - float(dd["ancho"])) > 2 + esc or abs(h * esc - float(dd["alto"])) > 2 + esc:
                    malas.append("la cámara contenida no está a escala uniforme (se deforma)")
                if x0 < 0 or y0 < 0 or x0 + w > ancho_v or y0 + h > alto_v:
                    malas.append(f"el recorte de la cámara se sale de la fuente {ancho_v}x{alto_v}")
                y = max(y, float(d["y"]) + float(d["alto"]))
                continue
            if float(d["x"]) != 0 or float(d["ancho"]) != marca.ancho:
                malas.append(f"el panel {p.get('nombre')} no ocupa todo el ancho ({d})")
            if float(d["y"]) > y + 1e-6:
                malas.append(f"hueco de {float(d['y']) - y:g} px antes del panel {p.get('nombre')}")
            elif float(d["y"]) < y - 1e-6:
                malas.append(f"el panel {p.get('nombre')} se solapa con el anterior")
            y = max(y, float(d["y"]) + float(d["alto"]))
            x0, y0, w, h, esc = (float(r[k]) for k in ("x", "y", "ancho", "alto", "escala"))
            cubrir = max(float(d["ancho"]) / w, float(d["alto"]) / h)
            if esc < cubrir - 1e-3:
                malas.append(f"el panel {p.get('nombre')}: escala {esc:.3f} menor que la de cubrir {cubrir:.3f}")
            if abs(w * esc - float(d["ancho"])) > 2 * esc or abs(h * esc - float(d["alto"])) > 2 * esc:
                malas.append(f"el recorte del panel {p.get('nombre')} no llena su destino")
            if x0 < 0 or y0 < 0 or x0 + w > ancho_v or y0 + h > alto_v:
                malas.append(f"el recorte del panel {p.get('nombre')} se sale de la fuente {ancho_v}x{alto_v}")
        if abs(y - marca.alto) > 1e-6:
            malas.append(f"los paneles llegan hasta y={y:g} y el cuadro mide {marca.alto}")
    except (KeyError, TypeError, ValueError) as e:
        malas.append(f"paneles mal formados ({type(e).__name__}: {e})")
    return malas


def problemas_division(plan: dict, marca) -> list[str]:
    """Reglas de la disposición dividida sobre el plan: facecam arriba con su alto, juego abajo sin tocar la facecam,
    la cara de la detección dentro del recorte de arriba y ninguna placa sobre ella."""
    geo = plan.get("geometria") or {}
    cfg = config(marca)
    if es_apilada(geo):
        return _problemas_division_apilada(geo, marca)
    if es_titulada(geo):
        det = geo.get("deteccion") or {}
        return ["la titulada es sólo para clips sin facecam"] if det.get("modo") == DIVIDIDA else []
    malas = []
    try:
        ps = {p["nombre"]: p for p in geo["paneles"]}
        pf, pj = ps["facecam"], ps["juego"]
        alto_f = float(cfg["alto_facecam"])
        d = pf.get("marco") or pf["destino"]
        if float(d["y"]) != 0 or abs(float(d["alto"]) - alto_f) > float(cfg["tolerancia_alto"]) * alto_f:
            malas.append(f"el panel de la facecam debe ir arriba con alto {alto_f:g} ± "
                         f"{float(cfg['tolerancia_alto']):.0%} y va en y={d['y']} con alto {d['alto']}")
        if float(pj["destino"]["y"]) < float(d["y"]) + float(d["alto"]) - 1e-6:
            malas.append("el panel del juego no va debajo del de la facecam")
        det = geo["deteccion"]
        fc, cara = det["facecam"], det["cara"]
        rf, rj = pf["recorte"], pj["recorte"]
        if float(rf["escala"]) > float(cfg["max_escala_facecam"]):
            malas.append(f"la facecam se amplía a escala {float(rf['escala']):.2f} y el tope es {float(cfg['max_escala_facecam']):g}")
        rfc = {k: rf[k] for k in ("x", "y", "ancho", "alto")}
        rjc = {k: rj[k] for k in ("x", "y", "ancho", "alto")}
        if _interseca(rjc, fc):
            malas.append("el recorte del juego toca la facecam de la fuente")
        if not _dentro(cara, rfc, tol=2):
            malas.append("el panel de arriba no es la facecam: la cara detectada no está dentro de su recorte")
        pc = cfg.get("panel_camara")
        if pc:
            if float(rfc["ancho"]) > float(pc["ancho_caras"]) * float(cara["ancho"]) + 4:
                malas.append("el panel de arriba es más ancho que la cámara (mete juego por los lados)")
            if float(rfc["alto"]) > float(cara["alto"]) / float(pc["cara_alto_panel"]) + 4 and \
                    float(rf["escala"]) < float(pc["max_escala"]) - 1e-6 and float(rfc["alto"]) > float(cara["alto"]) * 1.2:
                malas.append("la cámara no va lo más cerca posible: el recorte deja de más arriba y abajo de la cara")
            if _interseca(rjc, rfc):
                malas.append("el recorte del juego toca el de la cámara")
        cx, cy = rfc["x"] + rfc["ancho"] / 2, rfc["y"] + rfc["alto"] / 2
        if not (fc["x"] <= cx <= fc["x"] + fc["ancho"] and fc["y"] <= cy <= fc["y"] + fc["alto"]):
            malas.append("el panel de arriba no es la facecam: su recorte no está centrado en ella")
        c = geo["cara"]
        if not _dentro(c, {"x": 0, "y": 0, "ancho": marca.ancho, "alto": float(d["alto"])}, tol=1):
            malas.append("la cara no queda entera dentro del panel de arriba")
        malas += problemas_placas(geo.get("capas") or [], c, marca)
    except (KeyError, TypeError, ValueError) as e:
        malas.append(f"el plan dividido está incompleto ({type(e).__name__}: {e})")
    return malas


def _problemas_division_apilada(geo: dict, marca) -> list[str]:
    """Reglas de la apilada sobre el plan: la cámara de arriba es la facecam detectada (entera), la cara queda entera
    dentro del panel de arriba y ninguna placa la toca; la cámara del juego va desenfocada."""
    malas = []
    try:
        ps = {p["nombre"]: p for p in geo["paneles"]}
        pf = ps["facecam"]
        det = geo["deteccion"]
        fc, cara = det["facecam"], det["cara"]
        rf = {k: float(pf["recorte"][k]) for k in ("x", "y", "ancho", "alto")}
        if not _dentro(cara, rf, tol=2):
            malas.append("el panel de arriba no es la facecam: la cara detectada no está dentro de su recorte")
        area_fc = float(fc["ancho"]) * float(fc["alto"])
        ix = max(0.0, min(rf["x"] + rf["ancho"], fc["x"] + fc["ancho"]) - max(rf["x"], fc["x"]))
        iy = max(0.0, min(rf["y"] + rf["alto"], fc["y"] + fc["alto"]) - max(rf["y"], fc["y"]))
        if area_fc <= 0 or ix * iy < 0.95 * area_fc:
            malas.append("la cámara no va entera: el recorte de arriba deja fuera parte de la facecam")
        c, d = geo["cara"], pf["destino"]
        if not _dentro(c, d, tol=1):
            malas.append("la cara no queda entera dentro del panel de arriba")
        if not geo.get("tapar"):
            malas.append("la facecam que trae el juego no va desenfocada (la cara se vería dos veces)")
        malas += problemas_placas(geo.get("capas") or [], c, marca)
    except (KeyError, TypeError, ValueError) as e:
        malas.append(f"el plan apilado está incompleto ({type(e).__name__}: {e})")
    return malas


# ---------------------------------------------------------------- muestra de la detección (para las muestras)

def dibujar(imagen, det: dict, ruta) -> None:
    """Guarda en `ruta` (PNG) el fotograma con las cajas detectadas: cara, facecam, estorbos y juego."""
    from PIL import ImageDraw
    img = imagen.convert("RGB")
    d = ImageDraw.Draw(img)
    grosor = max(3, img.width // 300)

    def marco(c, color, etiqueta):
        d.rectangle((c["x"], c["y"], c["x"] + c["ancho"], c["y"] + c["alto"]), outline=color, width=grosor)
        d.text((c["x"] + grosor + 2, c["y"] + grosor + 2), etiqueta, fill=color)
    if det.get("juego"):
        marco(det["juego"], (0, 220, 0), "juego")
    if det.get("facecam"):
        marco(det["facecam"], (0, 140, 255), "facecam")
    for e in det.get("estorbos") or []:
        marco(e, (255, 160, 0), f"estorbo: {e.get('tipo', '')}")
    if det.get("cara"):
        marco(det["cara"], (255, 0, 0), "cara")
    d.text((8, 8), f"modo {det.get('modo')}: {det.get('motivo')}", fill=(255, 255, 255))
    img.save(ruta)
