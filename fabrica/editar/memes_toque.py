"""Memes del toque (Kevin, 3 dic: «toque sin música… efectos de sonido como el "fahh" o efectos así de memes»).

Biblioteca de la semana para los Shorts: la misma fuente que el video largo (los Populares de Myinstants filtrados por
Gemini, fabrica/largo/memes.py) más los fijos que pide Kevin (`toque.memes_fijos`, el primer resultado de buscarlos en
Myinstants). En `estado/memes-toque.json` sólo quedan nombre, página y URL del MP3 (el repo es público: nada de audio);
el MP3 se baja en el runner al armar la toma. Uno por clip como mucho, máximo 2,5 s, en el pico; no se repite el de
las últimas tomas. Si ninguno encaja (Gemini dice «ninguno»), va el golpe CC0 de la biblioteca propia.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import cargar_yaml, raiz_repo
from ..largo import memes

RUTA = "estado/memes-toque.json"


def _ruta(raiz) -> Path:
    return raiz_repo(raiz) / RUTA


def _leer(raiz) -> dict:
    try:
        d = json.loads(_ruta(raiz).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _escribir(raiz, d: dict) -> None:
    ruta = _ruta(raiz)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def cfg_largo(raiz) -> dict:
    return (cargar_yaml("config/largo.yml", raiz) or {}).get("memes") or {}


def sin_excluidos(lista: list[memes.Meme], excluir) -> list[memes.Meme]:
    malos = [str(x).lower() for x in excluir or [] if str(x).strip()]
    return [m for m in lista if not any(x in m.nombre.lower() for x in malos)]


def buscar(texto: str, abrir=urllib.request.urlopen) -> memes.Meme | None:
    """El primer resultado de buscar `texto` en Myinstants (misma página que los Populares)."""
    url = f"{memes.BASE}/es/search/?name={urllib.parse.quote(texto)}"
    lista = memes.leer_populares(memes._bajar_texto(url, abrir), "busqueda")
    return lista[0] if lista else None


def biblioteca(raiz, clave: str, ahora: datetime, cfg: dict, salida=print,
               abrir=urllib.request.urlopen) -> list[memes.Meme]:
    """La de la semana (guardada) o una nueva. Nunca lanza: sin red ni Gemini, la lista puede quedar vacía."""
    d = _leer(raiz)
    try:
        fresca = ahora - datetime.fromisoformat(d["medida"]) < timedelta(days=float(cfg["memes_dias"]))
    except (KeyError, TypeError, ValueError):
        fresca = False
    if fresca and d.get("memes"):
        return [memes.Meme(**{k: v for k, v in m.items() if k in memes.Meme.__dataclass_fields__})
                for m in d["memes"]]
    cl = cfg_largo(raiz)
    elegidos: list[memes.Meme] = []
    try:
        cand = memes.populares(list(cl.get("paises") or ["gt", "mx", "es", "us"]), abrir=abrir, salida=salida)
        cand = sin_excluidos(cand[:int(cl.get("max_candidatos", 80))], cl.get("excluir"))
        elegidos = memes.filtrar(cand, clave, memes._modelos(raiz), int(cl.get("max_biblioteca", 16)),
                                 abrir=abrir, salida=salida) if cand else []
    except Exception as e:  # noqa: BLE001 — sin la semana nueva, siguen los fijos y la anterior
        salida(f"toque: no se pudo leer los memes de la semana ({type(e).__name__}: {e})")
    semana_nueva = bool(elegidos)        # sin el filtro de Gemini (429, red) no se guarda: se reintenta en la próxima
    for fijo in cfg.get("memes_fijos") or []:
        try:
            m = buscar(str(fijo["buscar"]), abrir)
        except Exception as e:  # noqa: BLE001
            salida(f"toque: no se pudo buscar {fijo.get('buscar')!r} ({type(e).__name__})")
            continue
        if m and m.mp3 not in {x.mp3 for x in elegidos}:
            m.categoria = str(fijo.get("categoria") or "fail")
            elegidos.insert(0, m)
    if not semana_nueva and d.get("memes"):      # mejor la de la semana pasada (que ya trae los fijos) que nada
        return biblioteca(raiz, clave, ahora, {**cfg, "memes_dias": 3650}, salida, abrir)
    if semana_nueva:
        _escribir(raiz, {**d, "medida": ahora.astimezone(timezone.utc).isoformat(),
                         "memes": [{k: v for k, v in asdict(m).items() if k not in ("ruta", "duracion")}
                                   for m in elegidos]})
    return elegidos


def elegir(raiz, texto: str, lib: list[memes.Meme], clave: str, cfg: dict, salida=print,
           abrir=urllib.request.urlopen) -> memes.Meme | None:
    """El meme que remata este clip según Gemini, sin repetir los de las últimas tomas. None: ninguno encaja."""
    usados = [str(u) for u in (_leer(raiz).get("usados") or [])][-int(cfg["memes_no_repetir"]):]
    opciones = [m for m in lib if m.nombre not in usados] or lib
    if not opciones or not clave:
        return None
    return memes.asignar([{"texto": texto}], opciones, clave, memes._modelos(raiz), abrir, salida).get(0)


def anotar_uso(raiz, meme: memes.Meme) -> None:
    d = _leer(raiz)
    d["usados"] = ([str(u) for u in d.get("usados") or []] + [meme.nombre])[-30:]
    _escribir(raiz, d)


def preparar(meme: memes.Meme, carpeta: Path, raiz, salida=print, abrir=urllib.request.urlopen) -> str | None:
    """Baja y normaliza el MP3 (máximo 2,5 s). Devuelve la ruta del WAV o None."""
    listos = memes.bajar([meme], Path(carpeta), cfg_largo(raiz), abrir=abrir, salida=salida)
    return listos[0].ruta if listos else None
