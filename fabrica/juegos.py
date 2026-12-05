"""Juegos de moda (Kevin, 3 dic 2026: «que elija por datos; Fortnite y Minecraft me parecen, pero que vayan a la moda»).

El juego de la temporada (GTA 6, `temporada.yml`) entra siempre. Además, una vez al día se mide qué juegos ven ahora
los directos en español de Twitch (suma de espectadores de los streams en vivo, sin categorías que no son juegos ni
las de apuestas) y entran los `max_extra` primeros; los `preferidos` de Kevin cuentan `bono_preferidos` veces sus
espectadores, pero sólo entran si llegan a `min_espectadores` (si no están de moda, no entran). La medida queda en
`estado/juegos-moda.json` con su fecha.

El reparto de las tomas del día va por turnos (`turnos`): por ejemplo base, moda 1, base, moda 2: la toma n.º k del día
prefiere el juego del turno k; si no hay candidato de ese juego, sale el mejor de los demás. Todo en
`config/juegos.yml`.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from .config import cargar_yaml, raiz_repo
from .registro import ZONA

POR_DEFECTO = {
    "activo": False, "max_extra": 2, "preferidos": [], "bono_preferidos": 1.5, "paginas_streams": 3,
    "min_espectadores": 3000, "excluidos": [], "hashtags_extra": ["#Gaming", "#Clips"], "cache_horas": 20,
    "turnos": ["base", 1, "base", 2], "paginas_clips_extra": 1, "max_streams_extra": 6,
    # 3 dic: buscar los 2 juegos extra en cada corrida tardó 663 s y no dejó tiempo para la toma. Ahora sólo se busca
    # el juego extra del turno, con tope de streamers y de segundos.
    "max_streamers_extra": 8, "presupuesto_extra_s": 120,
}


def config(raiz=None) -> dict:
    cfg = dict(POR_DEFECTO)
    try:
        d = cargar_yaml("config/juegos.yml", raiz)
    except Exception:  # noqa: BLE001
        d = None
    if isinstance(d, dict):
        cfg.update({k: v for k, v in d.items() if k in POR_DEFECTO})
    return cfg


def _ruta(raiz) -> Path:
    return raiz_repo(raiz) / "estado" / "juegos-moda.json"


def _clave(nombre: str) -> str:
    t = unicodedata.normalize("NFD", str(nombre or "").lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in t if unicodedata.category(c) != "Mn"))


def hashtag(nombre: str) -> str:
    """«Grand Theft Auto V» -> «#GrandTheftAutoV»; «Minecraft» -> «#Minecraft»."""
    t = unicodedata.normalize("NFD", str(nombre or ""))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    partes = re.findall(r"[A-Za-z0-9]+", t)
    return "#" + "".join(p[:1].upper() + p[1:] for p in partes) if partes else ""


def medir_moda(streams: list[dict], cfg: dict, base_id: str | None) -> list[dict]:
    """Juegos ordenados por espectadores en directo (con el bono de los preferidos), sin excluidos ni el base:
    [{"id", "nombre", "espectadores", "puntaje"}]. Sólo los que llegan a `min_espectadores`."""
    excl = {_clave(x) for x in cfg["excluidos"]}
    pref = {_clave(x) for x in cfg["preferidos"]}
    suma: dict[str, dict] = {}
    for s in streams:
        gid, nombre = str(s.get("game_id") or ""), str(s.get("game_name") or "")
        if not gid or not nombre or gid == str(base_id or "") or _clave(nombre) in excl:
            continue
        j = suma.setdefault(gid, {"id": gid, "nombre": nombre, "espectadores": 0})
        j["espectadores"] += int(s.get("viewer_count") or 0)
    juegos = [j for j in suma.values() if j["espectadores"] >= int(cfg["min_espectadores"])]
    for j in juegos:
        j["puntaje"] = j["espectadores"] * (float(cfg["bono_preferidos"]) if _clave(j["nombre"]) in pref else 1.0)
    return sorted(juegos, key=lambda j: -j["puntaje"])


def guardada(raiz, ahora: datetime, cfg: dict) -> dict | None:
    try:
        d = json.loads(_ruta(raiz).read_text(encoding="utf-8"))
        medida = datetime.fromisoformat(d["medida"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if ahora - medida > timedelta(hours=float(cfg["cache_horas"])):
        return None
    return d


def juegos_de_hoy(raiz, ahora: datetime, base: dict, streams_fn, escribir: bool = True) -> list[dict]:
    """[base, moda 1, moda 2...] con {"id", "nombre", "hashtags", "base"}. `streams_fn()` devuelve los streams en vivo
    en español (sólo se llama si la medida guardada es vieja). Si la medida falla, sólo el base."""
    cfg = config(raiz)
    lista = [{**base, "base": True}]
    if not cfg["activo"]:
        return lista
    d = guardada(raiz, ahora, cfg)
    if d is None:
        try:
            moda = medir_moda(streams_fn(), cfg, base.get("id"))
        except Exception:  # noqa: BLE001 (sin la medida, sale sólo el juego de la temporada)
            return lista
        d = {"medida": ahora.astimezone(ZONA).isoformat(timespec="seconds"), "juegos": moda[:10]}
        if escribir:                         # el diagnóstico no escribe nada en el repo
            try:
                _ruta(raiz).parent.mkdir(parents=True, exist_ok=True)
                _ruta(raiz).write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            except OSError:
                pass
    for j in (d.get("juegos") or [])[:int(cfg["max_extra"])]:
        tags = [hashtag(j["nombre"])] + [h for h in cfg["hashtags_extra"] if h]
        lista.append({"id": str(j["id"]), "nombre": str(j["nombre"]), "hashtags": [t for t in tags if t][:3],
                      "base": False})
    return lista


def preferido_del_turno(juegos: list[dict], n_hoy: int, cfg: dict) -> str | None:
    """El id de juego que prefiere la toma n.º `n_hoy` del día según `turnos` («base» o el puesto de moda)."""
    turnos = list(cfg["turnos"]) or ["base"]
    t = turnos[n_hoy % len(turnos)]
    if t == "base":
        return next((j["id"] for j in juegos if j.get("base")), None)
    extras = [j for j in juegos if not j.get("base")]
    try:
        return extras[int(t) - 1]["id"]
    except (ValueError, IndexError, TypeError):
        return next((j["id"] for j in juegos if j.get("base")), None)


def por_turno(candidatos: list, raiz, ahora: datetime) -> list:
    """Los candidatos del juego del turno primero (en su orden); después los demás. Sin juegos de moda, igual."""
    cfg = config(raiz)
    if not cfg["activo"]:
        return candidatos
    d = guardada(raiz, ahora, cfg) or {}
    temporada = cargar_yaml("temporada.yml", raiz) or {}
    base = {"id": str(temporada.get("twitch_game_id") or ""), "base": True}
    extras = [{"id": str(j["id"]), "base": False} for j in (d.get("juegos") or [])[:int(cfg["max_extra"])]]
    if not extras:
        return candidatos
    pref = preferido_del_turno([base] + extras, tomas_de_hoy(raiz, ahora), cfg)
    primero = [c for c in candidatos if str(getattr(c, "juego_id", "") or "") == pref]
    return primero + [c for c in candidatos if c not in primero]


def tomas_de_hoy(raiz, ahora: datetime) -> int:
    """Tomas hechas hoy (hora de Guatemala), contadas en `estado/recetas.jsonl`."""
    hoy = ahora.astimezone(ZONA).date().isoformat()
    try:
        lineas = (raiz_repo(raiz) / "estado" / "recetas.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    n = 0
    for ln in lineas:
        try:
            if json.loads(ln).get("fecha") == hoy:
                n += 1
        except ValueError:
            continue
    return n


def ids_de_moda(raiz, ahora: datetime) -> set[str]:
    """Ids de los juegos de moda de hoy (los `max_extra` de la medida guardada); vacío si está apagado o sin medida."""
    cfg = config(raiz)
    if not cfg["activo"]:
        return set()
    d = guardada(raiz, ahora, cfg) or {}
    return {str(j["id"]) for j in (d.get("juegos") or [])[:int(cfg["max_extra"])] if j.get("id")}


def del_turno(lista: list[dict], raiz, ahora: datetime) -> list[dict]:
    """De los juegos de hoy, los que se buscan en esta corrida: el base siempre y, si le toca, el extra del turno."""
    if len(lista) <= 1:
        return lista
    base = [j for j in lista if j.get("base")]
    pref = preferido_del_turno(lista, tomas_de_hoy(raiz, ahora), config(raiz))
    return base + [j for j in lista if not j.get("base") and j["id"] == pref]
