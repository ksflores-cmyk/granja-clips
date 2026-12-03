"""Shorts directo a YouTube, sin Buffer (Kevin, 3 dic 2026: subir los 6 Shorts del día, no sólo 2).

Buffer gratis deja 2 Shorts por canal cada 24 h (A-20261125-1, fabrica/shorts.py). La API de YouTube (Data API v3,
el mismo cliente y los mismos secretos que el video largo: fabrica/largo/youtube.py) no tiene ese tope: cada
subida gasta de su propia cuota (videos.insert, 100 al día por proyecto según la guía de cuota del 23 nov 2026),
muy por encima de los 6 huecos del día. Para programar: privacyStatus private + publishAt (YouTube lo publica
solo a esa hora).

Libro propio `estado/youtube-envios.json`, con el mismo criterio que el de Buffer: antes de subir se anota
`enviando`; luego queda `creado` (con video_id), `rechazado` (YouTube no abrió la subida: seguro que no hay video)
o `incierto` (la subida se cortó después de abrirse: puede existir). Un incierto NUNCA se repite a ciegas:
`reconciliar` lo busca entre las subidas del canal; si no aparece en 2 h queda `no_creado`.

Las tomas de campaña siguen por Buffer (su envío a la campaña lee el post de Buffer).
"""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import publicar
from .candado import candado
from .config import cargar_yaml, raiz_repo
from .largo import youtube
from .pausa import ZONA
from .textos import Descartada, es_de_campana

RUTA = "estado/youtube-envios.json"
# Si YouTube deja un Short privado pasada su hora (proyecto sin auditar bloqueado), los Shorts vuelven solos a Buffer
# mientras exista este archivo (se borra a mano cuando YouTube lo resuelva).
RUTA_BLOQUEO = "estado/youtube-bloqueado.json"
URL_SHORT = "https://youtube.com/shorts/{id}"
URL_CANAL_SUBIDAS = "https://www.googleapis.com/youtube/v3/channels?part=contentDetails&mine=true"
URL_LISTA = "https://www.googleapis.com/youtube/v3/playlistItems?part=snippet&maxResults=25&playlistId={id}"
ABIERTOS = ("enviando", "incierto")
SIN_VIDEO = ("rechazado", "no_creado")
# Rechazos de YouTube que son un retiro: alerta roja (PAUSA e issue), como un reclamo en Buffer.
RECHAZOS_ROJOS = ("copyright", "trademark", "legal", "claim", "termsOfUse", "inappropriate")

POR_DEFECTO = {"via": "buffer", "youtube_max_24h": 6, "programar_desde_minutos": 5, "reconciliar_tras_minutos": 15,
               "abandonar_tras_horas": 2, "revisar_dias": 3, "categoria": 20, "idioma": "es"}


class Incierto(Exception):
    """La subida pudo haberse completado: no se repite. El envío queda `incierto` hasta reconciliarlo."""


def config(raiz=None) -> dict:
    s = (cargar_yaml("config/horarios.yml", raiz) or {}).get("shorts") or {}
    return {**POR_DEFECTO, **{k: s[k] for k in POR_DEFECTO if k in s}}


def activo(raiz, env, ficha: dict | None = None) -> bool:
    """¿Este Short va directo a YouTube? Sí con `shorts.via: youtube`, los 3 secretos YT_* y si no es de campaña."""
    return config(raiz)["via"] == "youtube" and not youtube.faltan(env) and not (ficha and es_de_campana(ficha)) \
        and not (raiz_repo(raiz) / RUTA_BLOQUEO).exists()


# ---------------------------------------------------------------- libro

def _ruta(raiz) -> Path:
    return raiz_repo(raiz) / RUTA


def libro(raiz) -> list[dict]:
    try:
        datos = json.loads(_ruta(raiz).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in datos if isinstance(e, dict)] if isinstance(datos, list) else []


def _guardar(raiz, datos: list) -> None:
    ruta = _ruta(raiz)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_name(ruta.name + ".tmp")
    tmp.write_text(json.dumps(datos[-500:], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(ruta)


def _marcar(raiz, id_envio: str, **cambios) -> dict | None:
    with candado(_ruta(raiz)):
        datos = libro(raiz)
        fila = None
        for e in datos:
            if e.get("id") == id_envio:
                e.update(cambios)
                fila = e
        _guardar(raiz, datos)
        return fila


def _a_utc(iso: str) -> datetime:
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(timezone.utc)


def cuenta_24h(datos: list[dict], cuando: datetime) -> int:
    """Shorts directos con hora a menos de 24 h de `cuando` (los que seguro no existen no cuentan)."""
    n = 0
    for e in datos:
        if e.get("estado") in SIN_VIDEO:
            continue
        try:
            if abs((_a_utc(e["dueAt"]) - cuando).total_seconds()) < 24 * 3600:
                n += 1
        except (KeyError, ValueError, TypeError):
            continue
    return n


def admite(raiz, cuando: datetime) -> tuple[bool, str]:
    cfg = config(raiz)
    n = cuenta_24h(libro(raiz), cuando.astimezone(timezone.utc))
    if n >= int(cfg["youtube_max_24h"]):
        return False, f"tope de YouTube directo lleno: {n} de {cfg['youtube_max_24h']} en 24 h"
    return True, f"YouTube directo {n + 1} de {cfg['youtube_max_24h']} en 24 h"


def hay_pendiente(raiz) -> bool:
    """Hay subidas inciertas o a medias: conviene un ciclo para reconciliarlas."""
    return any(e.get("estado") in ABIERTOS for e in libro(raiz))


# ---------------------------------------------------------------- carga

def _snippet(textos: dict, cfg: dict) -> dict:
    texto = str(textos.get("texto") or "")
    primera = texto.splitlines()[0] if texto.strip() else ""
    titulo = " ".join(str(textos.get("titulo") or primera).split())
    if not titulo:
        raise Descartada("el Short no tiene título")
    etiquetas = []
    for h in list(textos.get("hashtags") or []) + list(textos.get("etiquetas") or []):
        t = str(h).lstrip("#").strip()
        if t and t.lower() not in {x.lower() for x in etiquetas}:
            etiquetas.append(t)
    return youtube.snippet_de(titulo, texto, {"etiquetas": etiquetas[:15], "categoria": cfg["categoria"],
                                              "idioma": cfg["idioma"]})


def _status(cuando: datetime, ahora: datetime, cfg: dict) -> dict:
    st = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": False, "embeddable": True,
          "license": "youtube"}
    if cuando - ahora >= timedelta(minutes=int(cfg["programar_desde_minutos"])):
        st.update(privacyStatus="private", publishAt=publicar.iso_utc(cuando))
    else:
        st["privacyStatus"] = "public"
    return st


def programar(raiz, cliente, toma: dict, ficha: dict | None, textos: dict, mp4, cuando: datetime, reloj) -> dict:
    """Sube el MP4 y lo deja programado a la hora del hueco. Devuelve {id, dueAt, url}.

    Lanza Descartada (seguro que no hay video) o Incierto (puede haberlo: no se repite)."""
    cfg = config(raiz)
    cuando = cuando.astimezone(timezone.utc)
    due = publicar.iso_utc(cuando)
    id_envio = f"shorts|{toma.get('numero')}|{due}"
    snippet = _snippet(textos, cfg)
    with candado(_ruta(raiz)):
        datos = libro(raiz)
        if any(e.get("id") == id_envio and e.get("estado") not in SIN_VIDEO for e in datos):
            raise Descartada("ese Short ya se subió (o quedó incierto): no se repite")
        datos.append({"id": id_envio, "plataforma": "shorts", "via": "youtube", "toma": toma.get("numero"),
                      "dueAt": due, "estado": "enviando",
                      "titulo": snippet["title"], "creado_en": reloj().astimezone(timezone.utc).isoformat(),
                      "datos": {"toma": {k: toma.get(k) for k in ("numero", "claves", "id_origen", "pilar",
                                                                  "gancho", "duracion_s", "fuente_id", "campana",
                                                                  "historia", "prueba", "prueba_nota",
                                                                  "nota_edicion")},
                                "textos": {k: textos.get(k) for k in ("texto", "titulo", "credito")},
                                "ficha_id": (ficha or {}).get("id")}})
        _guardar(raiz, datos)
    try:
        cliente.token()
    except youtube.ErrorYouTube as e:
        _marcar(raiz, id_envio, estado="rechazado", motivo=str(e)[:200])
        raise Descartada(f"YouTube: {e}") from None
    try:
        vid = cliente.subir(Path(mp4), snippet, _status(cuando, reloj().astimezone(timezone.utc), cfg))
    except (youtube.ErrorYouTube, urllib.error.URLError, OSError, TimeoutError) as e:
        if getattr(cliente, "ultima_sesion", None) is None:
            _marcar(raiz, id_envio, estado="rechazado", motivo=str(e)[:200])
            raise Descartada(f"YouTube no abrió la subida ({e})") from None
        _marcar(raiz, id_envio, estado="incierto", motivo=str(e)[:200])
        raise Incierto(f"la subida se cortó después de abrirse ({e}); se busca en el canal en el próximo ciclo") \
            from None
    fila = _marcar(raiz, id_envio, estado="creado", video_id=vid)
    _registrar(raiz, fila or {"datos": {"toma": toma, "textos": textos, "ficha_id": (ficha or {}).get("id")}},
               cuando, vid, reloj)
    _marcar(raiz, id_envio, registrado=True)
    return {"id": vid, "dueAt": due, "url": URL_SHORT.format(id=vid)}


def _registrar(raiz, entrada: dict, cuando: datetime, vid: str, reloj) -> None:
    """La fila del marcador (con el enlace del Short) y la huella del texto, como `Publicador._registrar`."""
    d = entrada.get("datos") or {}
    toma, textos = d.get("toma") or {}, d.get("textos") or {}
    local = cuando.astimezone(ZONA)
    num = f"{int(toma['numero']):03d}" if str(toma.get("numero", "")).isdigit() else str(toma.get("numero"))
    fuente_id = toma.get("fuente_id") or d.get("ficha_id") or ""
    publicar._anotar(raiz, {
        "id_clip": f"toma-{num}-shorts", "toma": toma.get("numero"),
        "fecha": local.date().isoformat(), "hora": local.strftime("%H:%M"),
        "plataforma": "shorts", "pilar": toma.get("pilar") or "", "fuente_id": fuente_id,
        "campana": toma.get("campana") or "",
        "gancho": toma.get("gancho") or "", "duracion_s": toma.get("duracion_s") or "",
        "credito": textos.get("credito") or "", "url": URL_SHORT.format(id=vid), "estado_campana": "",
        "notas": f"origen:{fuente_id} youtube:{vid}"
                 + (f"; prueba: {toma['prueba_nota']}" if toma.get("prueba_nota") else "")
                 + (f"; {toma['nota_edicion']}" if toma.get("nota_edicion") else ""),
        "historia": toma.get("historia") or "", "prueba": toma.get("prueba") or ""})
    ruta = publicar._ruta_estado(raiz, "buffer-textos.json")
    previos = publicar._leer_json(ruta, [])
    previos.append({"fecha": reloj().astimezone(ZONA).date().isoformat(), "plataforma": "shorts",
                    "huella": hashlib.sha256(publicar._cuerpo_sin_toma(str(textos.get("texto") or ""))
                                             .encode()).hexdigest()})
    publicar._escribir_json(ruta, previos[-300:])


# ---------------------------------------------------------------- mantenimiento

def _subidas_recientes(cliente) -> list[dict]:
    with cliente._pedir("GET", URL_CANAL_SUBIDAS) as r:
        items = youtube._leer(r).get("items") or []
    lista = ((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads") if items else None
    if not lista:
        return []
    with cliente._pedir("GET", URL_LISTA.format(id=urllib.parse.quote(lista))) as r:
        return youtube._leer(r).get("items") or []


def reconciliar(raiz, cliente, reloj, out=print) -> int:
    """Busca en el canal las subidas inciertas o a medias. Devuelve cuántas quedaron resueltas."""
    cfg, ahora = config(raiz), reloj().astimezone(timezone.utc)
    abiertos = []
    for e in libro(raiz):
        if e.get("estado") not in ABIERTOS:
            continue
        try:
            edad = ahora - _a_utc(e["creado_en"])
        except (KeyError, ValueError, TypeError):
            edad = timedelta(days=1)
        if edad >= timedelta(minutes=int(cfg["reconciliar_tras_minutos"])):
            abiertos.append((e, edad))
    if not abiertos:
        return 0
    subidas = _subidas_recientes(cliente)
    por_titulo = {}
    for it in subidas:
        sn = it.get("snippet") or {}
        vid = (sn.get("resourceId") or {}).get("videoId")
        if vid and sn.get("title"):
            por_titulo.setdefault(" ".join(sn["title"].split()), vid)
    resueltos = 0
    for e, edad in abiertos:
        vid = por_titulo.get(" ".join(str(e.get("titulo") or "").split()))
        if vid:
            fila = _marcar(raiz, e["id"], estado="creado", video_id=vid, reconciliado=True)
            if fila and not fila.get("registrado"):
                _registrar(raiz, fila, _a_utc(e["dueAt"]), vid, reloj)
                _marcar(raiz, e["id"], registrado=True)
            out(f"YouTube: la subida incierta {e['id']} sí existe ({URL_SHORT.format(id=vid)})")
            resueltos += 1
        elif edad >= timedelta(hours=float(cfg["abandonar_tras_horas"])):
            _marcar(raiz, e["id"], estado="no_creado")
            out(f"YouTube: la subida incierta {e['id']} no aparece en el canal: queda no_creado")
            resueltos += 1
    return resueltos


def revisar(raiz, cliente, reloj, out=print) -> list[str]:
    """Lee el estado real de los Shorts directos recientes (1 unidad de cuota por cada 50).

    Devuelve los motivos de alerta roja: YouTube rechazó un Short por derechos o normas, o lo quitó."""
    cfg, ahora = config(raiz), reloj().astimezone(timezone.utc)
    revisar_ = []
    for e in libro(raiz):
        if e.get("estado") != "creado" or not e.get("video_id") or e.get("cerrado"):
            continue
        try:
            due = _a_utc(e["dueAt"])
        except (KeyError, ValueError, TypeError):
            continue
        if timedelta(0) <= ahora - due <= timedelta(days=int(cfg["revisar_dias"])):   # ya llegó su hora
            revisar_.append(e)
    if not revisar_:
        return []
    ids = ",".join(e["video_id"] for e in revisar_[:50])
    with cliente._pedir("GET", f"{youtube.URL_VIDEOS}?part=status&id={urllib.parse.quote(ids, safe=',')}") as r:
        items = {it.get("id"): it.get("status") or {} for it in youtube._leer(r).get("items") or []}
    alertas = []
    for e in revisar_[:50]:
        st, vid = items.get(e["video_id"]), e["video_id"]
        due = _a_utc(e["dueAt"])
        if st is None:
            if ahora - due > timedelta(hours=1) and not e.get("avisado"):
                _marcar(raiz, e["id"], estado="desaparecido", avisado=True)
                alertas.append(f"el Short {URL_SHORT.format(id=vid)} ya no está en YouTube (¿retiro?)")
            continue
        subida = st.get("uploadStatus")
        if subida == "rejected":
            razon = st.get("rejectionReason") or "sin razón"
            _marcar(raiz, e["id"], estado="rechazado_yt", motivo=razon, cerrado=True)
            out(f"YouTube rechazó el Short {vid} ({razon})")
            if razon in RECHAZOS_ROJOS:
                alertas.append(f"YouTube rechazó el Short {URL_SHORT.format(id=vid)} por {razon}")
        elif subida == "failed":
            _marcar(raiz, e["id"], estado="fallido_yt", motivo=st.get("failureReason") or "", cerrado=True)
            out(f"YouTube no pudo procesar el Short {vid} ({st.get('failureReason') or 'sin razón'})")
        elif st.get("privacyStatus") == "public":
            if not e.get("publico"):
                _marcar(raiz, e["id"], publico=True)
            if ahora - due > timedelta(days=1):
                _marcar(raiz, e["id"], cerrado=True)
        elif ahora - due > timedelta(minutes=30) and not e.get("avisado_privado"):
            _marcar(raiz, e["id"], avisado_privado=True)
            out(f"AVISO: el Short {vid} sigue {st.get('privacyStatus')} después de su hora: "
                "los próximos Shorts vuelven a Buffer hasta revisarlo")
            bloqueo = raiz_repo(raiz) / RUTA_BLOQUEO
            if not bloqueo.exists():
                bloqueo.write_text(json.dumps({"desde": ahora.isoformat(), "video": vid,
                                               "estado": st.get("privacyStatus")}, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
    return alertas


def mantenimiento(raiz, env, reloj, out=print, cliente=None) -> list[str]:
    """Reconciliar y revisar. Nunca corta el ciclo por un fallo de red o de cuota: lo anota y sigue."""
    if youtube.faltan(env):
        return []
    if not hay_pendiente(raiz) and not any(e.get("estado") == "creado" and not e.get("cerrado")
                                           for e in libro(raiz)):
        return []
    try:
        cliente = cliente or youtube.Cliente(env)
        reconciliar(raiz, cliente, reloj, out)
        return revisar(raiz, cliente, reloj, out)
    except Exception as e:  # noqa: BLE001 — lo ya publicado no se arriesga por una lectura: se anota y sigue
        out(f"YouTube (mantenimiento): {type(e).__name__}: {e}")
        return []
