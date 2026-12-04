"""Toque de edición (Kevin, 3 dic: «un pequeño toque a los clips… que no parezca IA»; «toque sin música… efectos de
sonido como el "fahh" o efectos así de memes»).

Sobre la toma ya renderizada (1080x1920) y aprobada por las puertas, en el pico de audio (la reacción más fuerte del
streamer, entre el 15 % y el 85 % del clip):
- zoom de golpe, sin rampa (como un corte de editor), con un temblor corto que se apaga;
- un meme de la semana que remate el momento (fabrica/editar/memes_toque.py) o, si ninguno encaja, el golpe CC0;
  mientras suena, el audio del clip baja un poco para que se oiga.
Sin música. Si algo falla, o la toma con toque no pasa la puerta técnica, sale la toma sin toque: nunca se pierde.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np

POR_DEFECTO = {
    "activo": False,
    "zoom": 1.10,            # 1/zoom del cuadro queda en pantalla durante el golpe
    "duracion_s": 0.45,      # cuánto dura el zoom
    "temblor_px": 9,         # amplitud del temblor al empezar (se apaga hasta 0)
    "memes": True,           # meme de la semana en el pico (si no, o si ninguno encaja, el golpe CC0)
    "meme_db": -3.0,
    "agachar_db": -6.0,      # el audio del clip mientras suena el efecto
    "sfx_tipo": "boom",      # el golpe CC0 de respaldo (marca/sfx)
    "sfx_db": -6.0,
    "memes_dias": 7,
    "memes_no_repetir": 3,
    "memes_fijos": [],
    "desde": 0.15,           # el pico se busca entre estas fracciones del clip
    "hasta": 0.85,
    "ventana_s": 0.3,
}
ANCHO, ALTO = 1080, 1920


class ErrorToque(Exception):
    pass


def config(marca: dict | None) -> dict:
    t = (marca or {}).get("toque") or {}
    return {**POR_DEFECTO, **{k: t[k] for k in POR_DEFECTO if k in t}}


def duracion(ruta) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(ruta)],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        raise ErrorToque(f"no se pudo medir {Path(ruta).name}") from None


def pico_de_audio(mp4, cfg: dict) -> float | None:
    """Centro de la ventana más fuerte (RMS) dentro del tramo permitido. None si no hay audio."""
    tasa = 8000
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-vn", "-ac", "1", "-ar", str(tasa),
                        "-f", "s16le", "-"], capture_output=True, timeout=120)
    if r.returncode != 0 or not r.stdout:
        return None
    x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n = max(1, int(cfg["ventana_s"] * tasa))
    if len(x) < 2 * n:
        return None
    paso = n // 3 or 1
    energia = np.sqrt(np.convolve(x * x, np.ones(n) / n, mode="valid")[::paso])
    t = np.arange(len(energia)) * paso / tasa + cfg["ventana_s"] / 2
    total = len(x) / tasa
    ok = (t >= cfg["desde"] * total) & (t <= cfg["hasta"] * total)
    if not ok.any() or float(energia[ok].max()) < 1e-4:
        return None
    return float(t[ok][int(np.argmax(energia[ok]))])


def filtros(tp: float, cfg: dict, sfx_db: float | None, dur_sfx: float) -> tuple[str, str]:
    """(filter_complex, etiqueta del audio final). Entradas: 0 = toma, 1 = efecto (si `sfx_db` no es None)."""
    z = float(cfg["zoom"])
    w, h = int(round(ANCHO / z / 2)) * 2, int(round(ALTO / z / 2)) * 2
    d, s = float(cfg["duracion_s"]), float(cfg["temblor_px"])
    env = f"max(0\\,1-(t-{tp:.3f})/{d:.3f})"
    x = f"(in_w-{w})/2+{s:g}*sin(2*PI*t*13)*{env}"
    y = f"(in_h-{h})/2+{s:g}*cos(2*PI*t*11)*{env}"
    partes = ["[0:v]split[va][vb]",
              f"[vb]crop={w}:{h}:'{x}':'{y}',scale={ANCHO}:{ALTO}:flags=lanczos,setsar=1[vz]",
              f"[va][vz]overlay=enable='between(t\\,{tp:.3f}\\,{tp + d:.3f})',scale=out_range=tv,format=yuv420p[v]"]
    if sfx_db is None:
        partes.append("[0:a]aresample=48000[a]")
        return ";".join(partes), "[a]"
    g = 10 ** (float(cfg["agachar_db"]) / 20)
    ms = int(round(tp * 1000))
    partes += [f"[0:a]aresample=48000,volume='if(between(t\\,{tp:.3f}\\,{tp + dur_sfx:.3f})\\,{g:.3f}\\,1)'"
               f":eval=frame[voz]",
               f"[1:a]aresample=48000,volume={float(sfx_db):g}dB,adelay={ms}|{ms}[efecto]",
               "[voz][efecto]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.89[a]"]
    return ";".join(partes), "[a]"


def aplicar(entrada, salida, cfg: dict, sfx_ruta=None, sfx_db: float | None = None, tp: float | None = None) -> dict:
    """Escribe `salida` con el toque. Devuelve {pico_s, efecto}. Lanza ErrorToque si no hay pico o ffmpeg falla."""
    dur = duracion(entrada)
    tp = tp if tp is not None else pico_de_audio(entrada, cfg)
    if tp is None:
        raise ErrorToque("el clip no tiene un pico de audio claro")
    tp = min(max(0.0, tp - 0.05), max(0.0, dur - float(cfg["duracion_s"])))   # el golpe entra justo antes del grito
    dur_sfx = min(duracion(sfx_ruta), max(0.1, dur - tp)) if sfx_ruta else 0.0
    db = (float(cfg["sfx_db"]) if sfx_db is None else float(sfx_db)) if sfx_ruta else None
    fc, a = filtros(tp, cfg, db, dur_sfx)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(entrada)]
    if sfx_ruta:
        cmd += ["-i", str(sfx_ruta)]
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", a, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{dur:.3f}",
            str(salida)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not Path(salida).is_file():
        raise ErrorToque(f"ffmpeg falló: {r.stderr.strip()[-300:]}")
    return {"pico_s": round(tp, 2), "efecto": bool(sfx_ruta)}


def a_la_toma(raiz, mp4: Path, texto: str, marca: dict, entorno: dict, carpeta: Path, revisar, salida=print,
              abrir=None) -> dict:
    """El toque sobre la toma aprobada, en su sitio. `revisar(ruta)` devuelve los rojos de la puerta técnica.

    Devuelve el bloque `toque` del plan. Nunca lanza: ante cualquier fallo la toma queda como estaba."""
    from . import memes_toque, sfx as mod_sfx
    cfg = config(marca)
    info: dict = {"aplicado": False}
    try:
        efecto, db, meme = None, None, None
        from .. import plazo
        if cfg["memes"] and (not plazo.activo() or plazo.queda(150)):     # sin tiempo del ciclo, el golpe CC0
            kw = {"abrir": abrir} if abrir else {}
            from datetime import datetime, timezone
            import os
            clave = (os.environ if entorno is None else entorno).get("GEMINI_API_KEY", "")
            lib = memes_toque.biblioteca(raiz, clave, datetime.now(timezone.utc), cfg, salida, **kw)
            meme = memes_toque.elegir(raiz, texto, lib, clave, cfg, salida, **kw)
            salida(f"toque: biblioteca de {len(lib)} memes; elegido: {meme.nombre if meme else 'ninguno'}")
            if meme:
                efecto = memes_toque.preparar(meme, Path(carpeta) / "meme", raiz, salida, **kw)
                db = float(cfg["meme_db"])
                if not efecto:
                    salida(f"toque: el meme {meme.nombre!r} no se pudo bajar: va el golpe CC0")
                    meme = None
        if not efecto:
            golpe = mod_sfx.de_tipo(raiz, cfg["sfx_tipo"])
            efecto, db = (golpe["ruta"], float(cfg["sfx_db"])) if golpe else (None, None)
        nuevo = Path(carpeta) / f"{mp4.stem}-toque.mp4"
        d = aplicar(mp4, nuevo, cfg, efecto, db)
        rojos = revisar(nuevo)
        if rojos:
            nuevo.unlink(missing_ok=True)
            return {**info, "motivo": "la puerta técnica no pasó con el toque: " + "; ".join(rojos)[:200]}
        shutil.move(str(nuevo), str(mp4))
        if meme:
            memes_toque.anotar_uso(raiz, meme)
        return {"aplicado": True, "pico_s": d["pico_s"],
                "efecto": (f"meme: {meme.nombre}" if meme else ("golpe CC0" if efecto else "ninguno")),
                **({"meme_pagina": meme.pagina} if meme else {})}
    except Exception as e:  # noqa: BLE001 — el toque nunca tumba una toma aprobada
        return {**info, "motivo": f"{type(e).__name__}: {e}"[:200]}
