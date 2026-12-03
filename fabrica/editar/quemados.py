"""Subtítulos quemados del streamer (Kevin, 3 dic 2026: «no pueden salir clips así», ni tapados ni recortados).

Segunda red además de Gemini (`subtitulos_quemados` de los ojos), que no siempre los ve: los subtítulos palabra por
palabra de herramientas de captions van en una caja de color saturado con letras blancas, en la mitad de abajo del
cuadro (los morados de las tomas 013 y 049). Se miran unos fotogramas del tramo: si en varios hay una caja así, el
clip no se usa. Los subtítulos del propio juego (texto blanco sin caja, «Andrés: …») no cuentan. Todo en
`marca.yml → quemados`.
"""
from __future__ import annotations

import numpy as np


def cajas_con_letras(rgb: np.ndarray, cfg: dict) -> list[tuple[int, int, int, int]]:
    """Cajas (x, y, w, h) de color saturado y casi lisas con letras blancas dentro, en la franja de abajo del cuadro."""
    import cv2

    alto, ancho = rgb.shape[:2]
    esc = float(cfg["ancho_analisis"]) / ancho
    img = cv2.resize(rgb, (int(cfg["ancho_analisis"]), max(2, int(round(alto * esc)))), interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_RGB2HSV)
    hh, ss, vv = hsv[:, :, 0].astype(np.int16), hsv[:, :, 1], hsv[:, :, 2]
    y0 = int(float(cfg["desde_y"]) * h)
    blanco = (ss < int(cfg["blanco_s_max"])) & (vv > int(cfg["blanco_v_min"]))
    color = (ss > int(cfg["color_s_min"])) & (vv > int(cfg["color_v_min"]))
    cajas = []
    paso = int(cfg["paso_tono"])
    nucleo = np.ones((5, 5), np.uint8)
    for t0 in range(0, 180, paso):
        m = color & (hh >= t0) & (hh < t0 + paso * 2)          # bandas de tono solapadas
        m[:y0] = False
        if int(m.sum()) < 20:
            continue
        cerrada = cv2.morphologyEx((m | (blanco & _vecindad(m))).astype(np.uint8), cv2.MORPH_CLOSE, nucleo)
        n, _, stats, _ = cv2.connectedComponentsWithStats(cerrada, connectivity=8)
        for i in range(1, n):
            x, y, bw, bh, area = (int(v) for v in stats[i])
            if not (float(cfg["min_ancho"]) * w <= bw <= float(cfg["max_ancho"]) * w):
                continue
            if not (float(cfg["min_alto"]) * h <= bh <= float(cfg["max_alto"]) * h) or bw < 1.2 * bh:
                continue
            if area < float(cfg["min_relleno"]) * bw * bh:
                continue
            dentro = blanco[y:y + bh, x:x + bw]
            f_blanco = float(dentro.mean())
            f_color = float(m[y:y + bh, x:x + bw].mean())
            if float(cfg["min_letras"]) <= f_blanco <= float(cfg["max_letras"]) and f_color >= float(cfg["min_color"]):
                cajas.append((int(x / esc), int(y / esc), int(bw / esc), int(bh / esc)))
    return cajas


def _vecindad(m: np.ndarray) -> np.ndarray:
    import cv2
    return cv2.dilate(m.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0


def _iou(a: tuple, b: tuple) -> float:
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def revisar(fotogramas: list[np.ndarray], cfg: dict) -> tuple[bool, str]:
    """(hay_subtitulos, detalle) con los fotogramas RGB del tramo.

    Un logo o un aviso fijo del stream (p. ej. «Capturado con …») es una caja que no se mueve: si la misma caja está
    en casi todos los fotogramas, no cuenta. Los subtítulos cambian de ancho con cada palabra y aparecen y desaparecen."""
    por_foto = [cajas_con_letras(f, cfg) for f in fotogramas]
    n = len(por_foto)
    fija = float(cfg["fija_fraccion"])
    con = 0
    for i, cajas in enumerate(por_foto):
        moviles = []
        for c in cajas:
            iguales = sum(1 for j, otras in enumerate(por_foto) if j != i and any(_iou(c, o) > 0.85 for o in otras))
            if n > 1 and iguales >= fija * (n - 1):
                continue                                         # logo o aviso fijo del stream
            moviles.append(c)
        if moviles:
            con += 1
    hay = con >= int(cfg["min_fotogramas"])
    return hay, f"caja de color con letras blancas que cambia en {con} de {n} fotogramas"


def revisar_video(ruta, inicio: float, duracion: float, cfg: dict) -> tuple[bool, str]:
    """Lee `cfg['fotogramas']` fotogramas repartidos en el tramo con ffmpeg y los revisa."""
    import subprocess

    n = max(1, int(cfg["fotogramas"]))
    fotos = []
    for k in range(n):
        t = inicio + duracion * (k + 0.5) / n
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(ruta), "-frames:v", "1",
                            "-vf", f"scale={int(cfg['ancho_analisis'])}:-2", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "pipe:1"], capture_output=True, timeout=30)
        if r.returncode != 0 or not r.stdout:
            continue
        ancho = int(cfg["ancho_analisis"])
        alto = len(r.stdout) // (3 * ancho)
        if alto < 2:
            continue
        fotos.append(np.frombuffer(r.stdout[:ancho * alto * 3], np.uint8).reshape(alto, ancho, 3))
    if not fotos:
        return False, "sin fotogramas"
    return revisar(fotos, cfg)
