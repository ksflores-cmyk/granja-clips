"""Muestra del toque (Kevin, 3 dic), en el ensayo forzado y en la nube. Sólo en la rama de muestra.

Con `toque.muestra_en_ensayo: true` en marca.yml, el ensayo forzado sube a YouTube, como «no listado», la toma con
el toque (el de producción: fabrica/editar/toque.py, sin música y con un meme de la semana) y, si hace falta, la de
antes. Los enlaces salen en un aviso (`::notice::`). Ningún video toca la PC de Kevin. Nunca rompe el ensayo.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .config import cargar_yaml
from .editar import toque
from .largo import youtube

URL = "https://youtu.be/{id}"


def activa(raiz) -> bool:
    return bool(((cargar_yaml("marca.yml", raiz) or {}).get("toque") or {}).get("muestra_en_ensayo"))


def _subir(cliente, mp4: Path, titulo: str) -> tuple[str, str]:
    snippet = youtube.snippet_de(titulo, "Muestra interna de edición de Guion Vivo. No listado.",
                                 {"etiquetas": [], "categoria": 20, "idioma": "es"})
    vid = cliente.subir(mp4, snippet, {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False,
                                       "containsSyntheticMedia": False, "embeddable": True})
    estado = (cliente.estado(vid).get("status") or {}).get("privacyStatus") or "¿?"
    return vid, estado


def hacer(raiz, env, mp4, numero, carpeta, out, cliente=None) -> dict | None:
    try:
        mp4, carpeta = Path(mp4), Path(carpeta)
        plan_ruta = mp4.with_suffix(".plan.json")
        bloque = {}
        if plan_ruta.is_file():
            bloque = (json.loads(plan_ruta.read_text(encoding="utf-8")) or {}).get("toque") or {}
        despues = carpeta / "muestra-toque.mp4"
        antes = None
        if bloque.get("aplicado"):
            shutil.copy2(mp4, despues)
        else:                                   # la toma no lo trae (no pasó la puerta, o el toque se omitió)
            antes = mp4
            shutil.copy2(mp4, despues)
            marca = cargar_yaml("marca.yml", raiz) or {}
            marca = {**marca, "toque": {**(marca.get("toque") or {}), "activo": True}}
            # Para la muestra, el meme fijo que pidió Kevin (fahh): sin descripción del clip Gemini no elige ninguno.
            from datetime import datetime, timezone
            from .editar import memes_toque
            cfg = toque.config(marca)
            lib = memes_toque.biblioteca(raiz, env.get("GEMINI_API_KEY", ""), datetime.now(timezone.utc), cfg, out)
            meme = lib[0] if lib else None
            efecto = memes_toque.preparar(meme, carpeta / "meme", raiz, out) if meme else None
            d = toque.aplicar(antes, despues, cfg, efecto, float(cfg["meme_db"]) if efecto else None)
            bloque = {"aplicado": True, "pico_s": d["pico_s"],
                      "efecto": f"meme: {meme.nombre}" if efecto else "sin efecto"}
        out(f"muestra del toque: {json.dumps(bloque, ensure_ascii=False)}")
        if not bloque.get("aplicado"):
            return None
        if youtube.faltan(env) and cliente is None:
            out("muestra del toque: sin los secretos YT_*, queda sólo en el artefacto del ensayo")
            return {"toque": bloque}
        cliente = cliente or youtube.Cliente(env)
        efecto = str(bloque.get("efecto") or "")
        d, ed = _subir(cliente, despues, f"Muestra del toque 2 · {efecto[:60]} · toma {numero}")
        linea = f"con toque ({efecto}) {URL.format(id=d)} ({ed})"
        if antes is not None:
            a, ea = _subir(cliente, antes, f"Muestra del toque 2 · antes · toma {numero}")
            linea = f"antes {URL.format(id=a)} ({ea}) · " + linea
        out(f"::notice title=Muestra del toque::{linea}")
        return {"toque": bloque, "despues": d}
    except Exception as e:  # noqa: BLE001 — la muestra nunca rompe el ensayo
        out(f"muestra del toque: no se pudo ({type(e).__name__}: {e})")
        return None
