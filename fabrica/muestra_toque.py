"""Muestra del toque (Kevin, 3 dic: «6. muestra del toque»), en el ensayo forzado y en la nube.

Con `toque.muestra_en_ensayo: true` en marca.yml, el ensayo forzado aplica el toque (fabrica/editar/toque.py) a la
toma que produjo y sube a YouTube, como «no listado», el antes y el después. Los enlaces salen en un aviso
(`::notice::`) de la corrida. Así Kevin la ve en el teléfono y ningún video toca su PC. Nunca rompe el ensayo.
"""
from __future__ import annotations

from pathlib import Path

from .config import cargar_yaml
from .editar import musica as mod_musica
from .editar import sfx as mod_sfx
from .editar import toque
from .largo import youtube

URL = "https://youtu.be/{id}"


def activa(raiz) -> bool:
    return bool(((cargar_yaml("marca.yml", raiz) or {}).get("toque") or {}).get("muestra_en_ensayo"))


def _subir(cliente, mp4: Path, titulo: str, numero) -> tuple[str, str]:
    snippet = youtube.snippet_de(titulo, f"Muestra interna de edición de Guion Vivo (toma {numero}). No listado.",
                                 {"etiquetas": [], "categoria": 20, "idioma": "es"})
    vid = cliente.subir(mp4, snippet, {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False,
                                       "containsSyntheticMedia": False, "embeddable": True})
    estado = (cliente.estado(vid).get("status") or {}).get("privacyStatus") or "¿?"
    return vid, estado


def hacer(raiz, env, mp4, numero, carpeta, out, cliente=None) -> dict | None:
    """Aplica el toque y sube antes y después. Devuelve {antes, despues, detalle} o None si no se pudo."""
    try:
        cfg = toque.config(cargar_yaml("marca.yml", raiz))
        golpe = mod_sfx.de_tipo(raiz, cfg["sfx_tipo"])
        pista = mod_musica.elegir(raiz, int(numero)) if cfg["musica_baja"] else None
        salida = Path(carpeta) / "muestra-toque.mp4"
        detalle = toque.aplicar(mp4, salida, cfg, golpe and golpe["ruta"], pista and pista.get("ruta"))
        out(f"muestra del toque: {salida} (pico {detalle['pico_s']} s, golpe {'sí' if golpe else 'no'}, "
            f"música {'sí' if detalle['musica'] else 'no'})")
        if youtube.faltan(env) and cliente is None:
            out("muestra del toque: sin los secretos YT_*, queda sólo en el artefacto del ensayo")
            return {"detalle": detalle}
        cliente = cliente or youtube.Cliente(env)
        antes, ea = _subir(cliente, Path(mp4), f"Muestra del toque · antes · toma {numero}", numero)
        despues, ed = _subir(cliente, salida, f"Muestra del toque · después · toma {numero}", numero)
        out(f"::notice title=Muestra del toque::antes {URL.format(id=antes)} ({ea}) · "
            f"después {URL.format(id=despues)} ({ed})")
        return {"antes": antes, "despues": despues, "detalle": detalle, "estados": (ea, ed)}
    except Exception as e:  # noqa: BLE001 — la muestra nunca rompe el ensayo
        out(f"muestra del toque: no se pudo ({type(e).__name__}: {e})")
        return None
