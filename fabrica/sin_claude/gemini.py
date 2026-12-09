"""Gemini sólo para lenguaje (API gratuita, sin SDK). Nunca lanza: sin respuesta válida devuelve None y el flujo
escribe «sin lectura hoy» y sigue en verde (decisión de Kevin, 7 dic 2026)."""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from .. import red
from ..config import raiz_repo

URL = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
TOPE_ENTRADA = 60_000           # caracteres de datos que se mandan
MINIMO_S = 15                   # con menos tiempo que esto en el presupuesto del flujo, no se llama a otro modelo


def abrir_seguro(req, timeout=None):
    """urlopen que no sigue redirecciones a otro origen con la clave en el encabezado (como fabrica/red.py)."""
    return urllib.request.build_opener(red.ManejadorRedireccion).open(req, timeout=timeout)


class Reloj:
    """Presupuesto total de tiempo de un flujo: `restante()` en segundos (None: sin tope)."""

    def __init__(self, segundos: float | None = None, ahora=time.monotonic):
        self.ahora = ahora
        self.fin = None if segundos is None else ahora() + segundos

    def restante(self) -> float | None:
        return None if self.fin is None else max(0.0, self.fin - self.ahora())


def cupo_en_pausa(raiz=None, ahora: float | None = None) -> bool:
    """La fábrica anota en estado/modelos-cuota.json si Gemini quedó en pausa por cuota (sólo se lee)."""
    try:
        d = json.loads((raiz_repo(raiz) / "estado" / "modelos-cuota.json").read_text(encoding="utf-8"))
        hasta = float(((d.get("proveedores") or {}).get("gemini") or {}).get("pausa_hasta") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return hasta > (time.time() if ahora is None else ahora)


def _json_de(texto: str):
    try:
        return json.loads(texto)
    except (TypeError, ValueError):
        m = re.search(r"[\[{].*[\]}]", texto or "", re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except ValueError:
            return None


def pedir_json(instruccion: str, datos: str, modelos: list[str], clave: str, validar=None,
               abrir=abrir_seguro, tiempo: float = 60, reloj: Reloj | None = None) \
        -> tuple[object | None, str | None, list[str]]:
    """(respuesta, modelo, notas). Prueba los modelos en orden hasta un JSON que pase `validar` (si se da), sin pasar
    del presupuesto del flujo (`reloj`)."""
    notas: list[str] = []
    if not clave:
        return None, None, ["sin GEMINI_API_KEY"]
    cuerpo = json.dumps({
        "contents": [{"parts": [{"text": instruccion + "\n\nDATOS:\n" + datos[:TOPE_ENTRADA]}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }).encode("utf-8")
    for modelo in modelos:
        quedan = reloj.restante() if reloj else None
        if quedan is not None and quedan < MINIMO_S:
            notas.append("sin tiempo para otro modelo")
            break
        req = urllib.request.Request(URL.format(modelo=modelo), data=cuerpo,
                                     headers={"Content-Type": "application/json", "x-goog-api-key": clave})
        try:
            with abrir(req, timeout=tiempo if quedan is None else min(tiempo, quedan)) as r:
                respuesta = json.loads(r.read().decode("utf-8"))
            texto = respuesta["candidates"][0]["content"]["parts"][0]["text"]
        except urllib.error.HTTPError as e:
            notas.append(f"{modelo}: HTTP {e.code}")
            continue
        except Exception as e:  # noqa: BLE001 — se prueba el siguiente modelo
            notas.append(f"{modelo}: {type(e).__name__}")
            continue
        valor = _json_de(texto)
        if valor is None or (validar is not None and not validar(valor)):
            notas.append(f"{modelo}: respuesta sin el formato pedido")
            continue
        return valor, modelo, notas
    return None, None, notas


def motivo_corto(notas: list[str]) -> str:
    return "; ".join(notas)[:200] or "sin respuesta"
