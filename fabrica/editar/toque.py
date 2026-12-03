"""Toque de edición (Kevin, 3 dic: «un pequeño toque a los clips… que no parezca IA»). Por ahora, sólo la muestra.

Sobre la toma ya renderizada (1080x1920), en el pico de audio (la reacción más fuerte del streamer, entre el 15 % y el
85 % del clip):
- zoom de golpe, sin rampa (como un corte de editor), con un temblor corto que se apaga;
- un golpe grave de la biblioteca CC0 (`marca/sfx`, tipo `boom`);
- música baja de la biblioteca CC0 (`musica_baja`), siempre bajo la voz: se agacha cuando el streamer habla.
Todo se hace con ffmpeg en la nube; nunca en la PC de Kevin.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

POR_DEFECTO = {
    "zoom": 1.10,            # 1/zoom del cuadro queda en pantalla durante el golpe
    "duracion_s": 0.45,      # cuánto dura el zoom
    "temblor_px": 9,         # amplitud del temblor al empezar (se apaga hasta 0)
    "sfx_tipo": "boom",
    "sfx_db": -6.0,
    "musica_baja": True,
    "musica_db": -24.0,      # la pista, muy por debajo de la voz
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


def duracion(mp4) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(mp4)],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        raise ErrorToque(f"no se pudo medir {Path(mp4).name}") from None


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


def filtros(tp: float, cfg: dict, con_sfx: bool, con_musica: bool, dur: float) -> tuple[str, str]:
    """(filter_complex, etiqueta del audio final). Entradas: 0 = toma, 1 = golpe (si hay), 2 o 1 = música."""
    z = float(cfg["zoom"])
    w, h = int(round(ANCHO / z / 2)) * 2, int(round(ALTO / z / 2)) * 2
    d, s = float(cfg["duracion_s"]), float(cfg["temblor_px"])
    env = f"max(0\\,1-(t-{tp:.3f})/{d:.3f})"
    x = f"(in_w-{w})/2+{s:g}*sin(2*PI*t*13)*{env}"
    y = f"(in_h-{h})/2+{s:g}*cos(2*PI*t*11)*{env}"
    partes = ["[0:v]split[va][vb]",
              f"[vb]crop={w}:{h}:'{x}':'{y}',scale={ANCHO}:{ALTO}:flags=lanczos,setsar=1[vz]",
              f"[va][vz]overlay=enable='between(t\\,{tp:.3f}\\,{tp + d:.3f})'[v]"]
    audios = ["[voz]"]
    partes.append("[0:a]aresample=48000,asplit=2[voz][guia]" if con_musica else "[0:a]aresample=48000[voz]")
    idx = 1
    if con_sfx:
        ms = int(round(tp * 1000))
        partes.append(f"[{idx}:a]aresample=48000,volume={float(cfg['sfx_db']):g}dB,adelay={ms}|{ms}[golpe]")
        audios.append("[golpe]")
        idx += 1
    if con_musica:
        partes.append(f"[{idx}:a]aresample=48000,atrim=0:{dur:.3f},volume={float(cfg['musica_db']):g}dB,"
                      f"afade=t=in:d=0.4,afade=t=out:st={max(0.0, dur - 0.8):.3f}:d=0.8[pista]")
        partes.append("[pista][guia]sidechaincompress=threshold=0.03:ratio=8:attack=15:release=350[cama]")
        audios.append("[cama]")
    if len(audios) > 1:
        partes.append("".join(audios) + f"amix=inputs={len(audios)}:duration=first:normalize=0,"
                      "alimiter=limit=0.89[a]")
        salida = "[a]"
    else:
        salida = "[voz]"
    return ";".join(partes), salida


def aplicar(entrada, salida, cfg: dict, sfx_ruta=None, musica_ruta=None, tp: float | None = None) -> dict:
    """Escribe `salida` con el toque. Devuelve {pico_s, sfx, musica}. Lanza ErrorToque si no hay pico o ffmpeg falla."""
    dur = duracion(entrada)
    tp = tp if tp is not None else pico_de_audio(entrada, cfg)
    if tp is None:
        raise ErrorToque("el clip no tiene un pico de audio claro")
    tp = min(max(0.0, tp - 0.05), max(0.0, dur - float(cfg["duracion_s"])))   # el golpe entra justo antes del grito
    con_musica = bool(cfg["musica_baja"] and musica_ruta)
    fc, a = filtros(tp, cfg, bool(sfx_ruta), con_musica, dur)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(entrada)]
    if sfx_ruta:
        cmd += ["-i", str(sfx_ruta)]
    if con_musica:
        cmd += ["-stream_loop", "-1", "-i", str(musica_ruta)]
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", a, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{dur:.3f}",
            str(salida)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not Path(salida).is_file():
        raise ErrorToque(f"ffmpeg falló: {r.stderr.strip()[-300:]}")
    return {"pico_s": round(tp, 2), "sfx": bool(sfx_ruta), "musica": con_musica}
