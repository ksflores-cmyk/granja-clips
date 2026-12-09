"""Lectura del marcador (marcador.csv) y reescritura que conserva los bytes de las filas que no cambian."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime

from ..registro import CABECERA_MARCADOR
from .interruptor import ZONA

RE_BUFFER = re.compile(r"\bbuffer:([0-9a-f]{24})\b")
RE_YOUTUBE = re.compile(r"\byoutube:([A-Za-z0-9_-]{11})\b")


def filas(texto: str | None) -> list[dict]:
    if not texto:
        return []
    return list(csv.DictReader(io.StringIO(texto, newline="")))


def a_texto(lista: list[dict], cabecera: list[str] | None = None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    cab = cabecera or CABECERA_MARCADOR
    w.writerow(cab)
    for f in lista:
        w.writerow(["" if f.get(c) is None else f.get(c) for c in cab])
    return buf.getvalue()


def cabecera(texto: str | None) -> list[str]:
    if not texto:
        return list(CABECERA_MARCADOR)
    return next(csv.reader(io.StringIO(texto, newline="")), list(CABECERA_MARCADOR))


def momento(fila: dict) -> datetime | None:
    """Fecha y hora (GT) del hueco de la fila: cuándo sale (o salió) la toma."""
    try:
        return datetime.strptime(f"{fila.get('fecha', '')} {fila.get('hora', '')}", "%Y-%m-%d %H:%M").replace(tzinfo=ZONA)
    except ValueError:
        return None


def numero(valor) -> float | None:
    try:
        return float(str(valor).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def vistas(fila: dict) -> float | None:
    """La lectura más alta que tiene la fila (las vistas sólo suben: son pisos)."""
    vals = [numero(fila.get(c)) for c in ("vistas_72h", "vistas_24h", "vistas_12h")]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def post_buffer(fila: dict) -> str | None:
    m = RE_BUFFER.search(fila.get("notas") or "")
    return m.group(1) if m else None


def video_youtube(fila: dict) -> str | None:
    m = RE_YOUTUBE.search(fila.get("notas") or "")
    if m:
        return m.group(1)
    m = re.search(r"youtube\.com/shorts/([A-Za-z0-9_-]{11})", fila.get("url") or "")
    return m.group(1) if m else None
