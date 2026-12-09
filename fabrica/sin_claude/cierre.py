"""Cierre diario sin Claude: reemplaza la tarea «Clips · Cierre diario» (Kevin, «Migra y apaga»).

Corre al terminar la corrida de la fábrica de las 23:00 GT (y con cron de respaldo); si el día ya está cerrado, sale
enseguida. Sin modelo, salvo la propuesta:
1. Métricas de las tomas de las últimas 72 h al marcador: Buffer (TikTok, Reels y los Shorts viejos) con su API
   GraphQL, y los Shorts subidos directo con la API de YouTube. Lectura de menos de 12 h: no toca la fila (la recoge
   el cierre siguiente); 12-24 h: `vistas_12h`; 24-72 h: `vistas_24h`; más: `vistas_72h`. Una lectura en 0 o anterior a
   la publicación no se escribe (nunca se inventa). En activo, con una corrida de la fábrica en curso no escribe: la
   fábrica guarda el marcador al final de su corrida y el cierre espera a la siguiente.
2. Tres líneas fechadas en `aprendizajes.md` (gancho y pilar, red y ritmo, hora y streamer), con números del marcador.
3. La lección y la propuesta (no aplicada) las redacta Gemini; si no hay cupo, «sin lectura hoy» y sigue en verde.
4. `estado/cierre-diario.md`: el resumen del día para el Cuartel General, que ya no se escribe en cuartel-general.

Uso: python -m fabrica.sin_claude.cierre [--dia AAAA-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import yaml

from .. import red
from ..config import cargar_yaml, raiz_repo
from . import gemini, interruptor
from .efectos import Cambio, Efectos, leer
from .github import GitHub, repo as repo_de
from .marcador import a_texto, cabecera, filas as filas_marcador, momento, numero, post_buffer, video_youtube, vistas

RUTA_CIERRE = "estado/cierre-diario.md"
DIAS_GUARDADOS = 30
ESTADISTICAS_HORAS = 72
ENDPOINT_BUFFER = "https://api.buffer.com"
URL_YT = "https://www.googleapis.com/youtube/v3/videos?part=statistics&id={ids}"
MARCA = "(cierre sin Claude)"
ENCABEZADO = ("# Cierre diario de la Granja (sin Claude)\n\n"
              "Lo escribe `.github/workflows/cierre-diario.yml` cada noche después de la corrida de las 23:00 GT y "
              "reemplaza lo que la tarea de Claude «Clips · Cierre diario» dejaba en cuartel-general "
              "(`estado/proyectos/clips.md`): desde Actions ya no se escribe allá. El Cuartel General lo lee aquí. "
              "Más nuevo arriba; se guardan 30 días.\n")
# Métrica de Buffer -> columna del marcador (las vistas van aparte, por horas).
COLUMNAS = {"reactions": "likes", "shares": "compartidos", "comments": "comentarios", "saves": "guardados",
            "follows": "seguidores"}
EN_CURSO = ("queued", "in_progress", "waiting", "requested", "pending")


class ErrorLectura(Exception):
    """Una fuente de métricas no respondió como se esperaba (se anota y el cierre sigue)."""


@dataclass
class Lectura:
    fuente: str                  # buffer | youtube
    publicado: datetime
    leido: datetime
    metricas: dict = field(default_factory=dict)


def _t(texto) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _n(v: float) -> str:
    return str(int(round(v)))


def _miles(v: float) -> str:
    return f"{int(round(v)):,}".replace(",", " ")


# ---------------------------------------------------------------- qué día se cierra

def dia_a_cerrar(ahora: datetime, hora: str) -> date:
    h = interruptor.hora_de(hora, "23:00")
    return ahora.date() if ahora.time() >= h else ahora.date() - timedelta(days=1)


def ya_cerrado(texto: str | None, dia: date) -> bool:
    return bool(texto) and f"\n## {dia.isoformat()}\n" in "\n" + texto


# ---------------------------------------------------------------- lecturas

def _lit(v: str) -> str:
    return json.dumps(str(v))


def consulta_buffer(clave: str, query: str, transporte) -> dict:
    cab = {"Authorization": f"Bearer {clave}", "Content-Type": "application/json", "Accept": "application/json"}
    estado, _, datos = red.solicitar(transporte, "POST", ENDPOINT_BUFFER, cab, json.dumps({"query": query}).encode(),
                                     tiempo=60)
    if estado != 200:
        raise ErrorLectura(f"Buffer respondió {estado}")
    try:
        r = json.loads(datos.decode("utf-8"))
    except ValueError:
        raise ErrorLectura("Buffer: respuesta que no es JSON") from None
    if r.get("errors"):
        msgs = "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in r["errors"])
        raise ErrorLectura("Buffer: " + red.ocultar(msgs, [clave])[:200])
    return r.get("data") or {}


def leer_buffer(clave: str, org: str, canales: list[str], desde: datetime, hasta: datetime, buscados: set[str],
                transporte=None, max_llamadas: int = 6) -> tuple[dict, list[str]]:
    """{post_id: Lectura} de los posts enviados entre `desde` y `hasta`. Pagina hasta hallar todos o el tope."""
    transporte = transporte or red.transporte_urllib
    lecturas, notas, cursor = {}, [], None
    for llamada in range(max(1, max_llamadas)):
        despues = f", after: {_lit(cursor)}" if cursor else ""
        q = ("query { posts(first: 100%s, input: { organizationId: %s, filter: { status: [sent], channelIds: [%s], "
             "dueAt: { start: %s, end: %s } }, sort: [{ field: dueAt, direction: desc }] }) "
             "{ edges { node { id dueAt sentAt channelId metrics { type value } metricsUpdatedAt } } "
             "pageInfo { hasNextPage endCursor } } }"
             % (despues, _lit(org), ", ".join(_lit(c) for c in canales),
                _lit(desde.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                _lit(hasta.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))))
        data = consulta_buffer(clave, q, transporte).get("posts") or {}
        for e in data.get("edges") or []:
            nodo = (e or {}).get("node") or {}
            pid = nodo.get("id")
            enviado, leido = _t(nodo.get("sentAt") or nodo.get("dueAt")), _t(nodo.get("metricsUpdatedAt"))
            if not pid or not enviado:
                continue
            metricas = {}
            for m in nodo.get("metrics") or []:
                if isinstance(m, dict) and m.get("type") and numero(m.get("value")) is not None:
                    metricas[str(m["type"])] = numero(m.get("value"))
            # Sin métricas o con una lectura anterior a la publicación (+30 min): todavía no hay dato real.
            if not metricas or leido is None or leido < enviado + timedelta(minutes=30):
                continue
            lecturas[pid] = Lectura("buffer", enviado, leido, metricas)
        info = data.get("pageInfo") or {}
        if buscados <= set(lecturas) or not info.get("hasNextPage") or not info.get("endCursor"):
            break
        cursor = info["endCursor"]
        if llamada == max_llamadas - 1:
            notas.append(f"Buffer: tope de {max_llamadas} llamadas")
    return lecturas, notas


def leer_youtube(ids: list[str], publicados: dict, ahora: datetime, env=None, abrir=urllib.request.urlopen) \
        -> tuple[dict, list[str]]:
    """{video_id: Lectura} con la API de YouTube (al día, sin el retraso de Buffer). Usa los secretos YT_*."""
    from ..largo.youtube import Cliente, _leer
    if not ids:
        return {}, []
    try:
        cliente = Cliente(env=env, abrir=abrir)
        lecturas = {}
        for i in range(0, len(ids), 50):
            trozo = ",".join(urllib.parse.quote(x) for x in ids[i:i + 50])
            with cliente._pedir("GET", URL_YT.format(ids=trozo)) as r:
                items = _leer(r).get("items") or []
            for it in items:
                vid, st = it.get("id"), it.get("statistics") or {}
                if not vid or vid not in publicados:
                    continue
                metricas = {"views": numero(st.get("viewCount")), "reactions": numero(st.get("likeCount")),
                            "comments": numero(st.get("commentCount"))}
                lecturas[vid] = Lectura("youtube", publicados[vid], ahora,
                                        {k: v for k, v in metricas.items() if v is not None})
        return lecturas, []
    except Exception as e:  # noqa: BLE001 — una lectura que falla no tumba el cierre: queda «sin lectura»
        return {}, [f"YouTube: sin lectura ({type(e).__name__}: {str(e)[:120]})"]


# ---------------------------------------------------------------- marcador

def columna(horas: float) -> str | None:
    if horas < 12:
        return None
    if horas < 24:
        return "vistas_12h"
    if horas < 72:
        return "vistas_24h"
    return "vistas_72h"


def actualizar_fila(fila: dict, lectura: Lectura, dia: date) -> dict:
    """Los cambios de una fila (columna -> valor nuevo, y `notas`). Vacío si la lectura no trae nada nuevo.

    Una lectura de menos de 12 h no toca la fila (no tiene casilla y la recoge el cierre siguiente): así las filas más
    nuevas del marcador, que son las que la fábrica tiene al lado de lo que agrega al final, nunca cambian por el
    cierre y el rebase de la fábrica no choca con él."""
    horas = (lectura.leido - lectura.publicado).total_seconds() / 3600
    if horas < 12:
        return {}
    sello = lectura.leido.astimezone(timezone.utc).strftime("%d %b %H:%MZ")
    notas = fila.get("notas") or ""
    if f"lectura {sello}" in notas:
        return {}
    cambios = {}
    col, v = columna(horas), lectura.metricas.get("views")
    if v is None:
        texto_v = "vistas sin dato"
    elif v <= 0:
        texto_v = "vistas=0 (sin dato)"
    else:
        actual = numero(fila.get(col))
        if actual is None or v > actual:
            cambios[col] = _n(v)
        texto_v = f"vistas={_n(v)} (piso)"
    for tipo, col_m in COLUMNAS.items():
        val = lectura.metricas.get(tipo)
        if val is None or col_m not in fila:
            continue
        actual = numero(fila.get(col_m))
        if val > 0 and (actual is None or val >= actual) and fila.get(col_m) != _n(val):
            cambios[col_m] = _n(val)
        elif val == 0 and (fila.get(col_m) or "") == "" and v:
            cambios[col_m] = "0"
    medio = lectura.metricas.get("averageTimeWatched")
    if medio and medio > 0 and "visto_medio_s" in fila:
        nuevo = f"{medio:.2f}".rstrip("0").rstrip(".")
        if fila.get("visto_medio_s") != nuevo:
            cambios["visto_medio_s"] = nuevo
    if not cambios:
        return {}                                    # la lectura no cambia nada: tampoco se agrega nota
    nota = f"{lectura.fuente} {dia.isoformat()} cierre sin Claude: lectura {sello} (~{horas:.0f} h tras publicar), {texto_v}"
    cambios["notas"] = f"{notas}; {nota}" if notas else nota
    return cambios


def calcular_cambios(lista: list[dict], lecturas: dict, dia: date, desde: datetime, hasta: datetime) -> dict:
    """{(id_clip, plataforma): cambios} de las filas de la ventana que tienen lectura nueva."""
    salida = {}
    for f in lista:
        m = momento(f)
        if not m or not (desde <= m <= hasta):
            continue
        vid = video_youtube(f) if f.get("plataforma") == "shorts" else None
        pid = post_buffer(f)
        lectura = (lecturas.get(vid) if vid else None) or (lecturas.get(pid) if pid else None)
        if lectura is None:
            continue
        cambios = actualizar_fila(f, lectura, dia)
        if cambios:
            salida[(f.get("id_clip"), f.get("plataforma"))] = cambios
    return salida


def recalcular_marcador(lecturas: dict, dia: date, desde: datetime, hasta: datetime):
    """Como `aplicar_marcador`, pero calcula los cambios sobre el marcador que hay en main en ese momento: si la fábrica
    lo cambió entre un intento de subir y el siguiente, nunca se pisa su trabajo (nunca baja un valor y la nota se
    agrega a las notas que hay ahora)."""
    def aplicar(texto: str | None) -> str | None:
        if not texto:
            return None
        return aplicar_marcador(calcular_cambios(filas_marcador(texto), lecturas, dia, desde, hasta))(texto)
    return aplicar


def aplicar_marcador(cambios: dict):
    def aplicar(texto: str | None) -> str | None:
        if not texto or not cambios:
            return None
        cab = cabecera(texto)
        lista = filas_marcador(texto)
        for f in lista:
            c = cambios.get((f.get("id_clip"), f.get("plataforma")))
            if c:
                f.update(c)
        return a_texto(lista, cab)
    return aplicar


# ---------------------------------------------------------------- números del día y aprendizajes

def _toma(f) -> int | None:
    v = numero(f.get("toma"))
    return int(v) if v is not None else None


def estadisticas(lista: list[dict], desde: datetime, hasta: datetime) -> dict:
    ventana = [f for f in lista if momento(f) and desde <= momento(f) <= hasta]
    con = [(f, vistas(f)) for f in ventana if vistas(f)]
    por_red: dict[str, list[float]] = {}
    por_hora: dict[str, list[float]] = {}
    por_fuente: dict[str, list[float]] = {}
    for f, v in con:
        por_red.setdefault(f.get("plataforma") or "?", []).append(v)
        por_hora.setdefault(f.get("hora") or "?", []).append(v)
        por_fuente.setdefault(f.get("fuente_id") or "?", []).append(v)
    ret = {"cortas": [], "largas": []}
    for f, _ in con:
        vm, dur = numero(f.get("visto_medio_s")), numero(f.get("duracion_s"))
        if f.get("plataforma") in ("reels", "tiktok") and vm and dur:
            ret["cortas" if dur <= 14 else "largas"].append(min(100.0, vm / dur * 100))
    tomas = sorted({t for t in (_toma(f) for f in ventana) if t is not None})
    orden = sorted(con, key=lambda x: -x[1])
    return {
        "tomas": [tomas[0], tomas[-1]] if tomas else [],
        "lecturas": len(con), "vistas": sum(v for _, v in con),
        "likes": sum(numero(f.get("likes")) or 0 for f, _ in con),
        "por_red": {r: {"n": len(v), "media": statistics.fmean(v), "mediana": statistics.median(v)}
                    for r, v in sorted(por_red.items())},
        "por_hora": {h: {"n": len(v), "media": statistics.fmean(v)} for h, v in sorted(por_hora.items())},
        "por_fuente": {s: {"n": len(v), "media": statistics.fmean(v)} for s, v in sorted(por_fuente.items())},
        "retencion": {k: (round(statistics.fmean(v)), len(v)) for k, v in ret.items() if v},
        "arriba": [_resumen_fila(f, v) for f, v in orden[:3]],
        "abajo": [_resumen_fila(f, v) for f, v in sorted(con, key=lambda x: x[1])[:2]
                  if (f, v) not in orden[:3]],
    }


def _resumen_fila(f: dict, v: float) -> dict:
    return {"toma": _toma(f), "gancho": f.get("gancho") or "", "fuente": f.get("fuente_id") or "",
            "red": f.get("plataforma") or "", "hora": f.get("hora") or "", "duracion_s": f.get("duracion_s") or "",
            "vistas": int(round(v))}


RED = {"shorts": "Shorts", "tiktok": "TikTok", "reels": "Reels"}


def _toma_txt(r: dict) -> str:
    dur = numero(r.get("duracion_s"))
    detalle = ", ".join(x for x in (r["fuente"], f"{dur:g} s" if dur else "", f"{r['hora']} GT" if r["hora"] else "") if x)
    return f"toma {r['toma']:03d} «{r['gancho']}» ({detalle}) {_miles(r['vistas'])} en {RED.get(r['red'], r['red'])}" \
        if isinstance(r.get("toma"), int) else f"«{r['gancho']}» {_miles(r['vistas'])} en {RED.get(r['red'], r['red'])}"


def lineas_aprendizajes(st: dict, dia: date) -> list[str]:
    d = dia.isoformat()
    if not st["lecturas"]:
        rango = f" (tomas {st['tomas'][0]:03d} a {st['tomas'][1]:03d})" if st["tomas"] else ""
        return [f"- {d} {MARCA}: gancho y pilar: sin lecturas nuevas de Buffer ni de YouTube en las 72 h{rango}; "
                "nada que concluir hoy.",
                f"- {d} {MARCA}: red y ritmo: sin datos para comparar redes ni horas hoy.",
                f"- {d} {MARCA}: estilo: sin cambios propuestos; el cierre de mañana vuelve a leer estas tomas."]
    rango = f"tomas {st['tomas'][0]:03d} a {st['tomas'][1]:03d}; " if st["tomas"] else ""
    l1 = (f"- {d} {MARCA}: gancho y pilar: en las 72 h ({rango}{st['lecturas']} lecturas, {_miles(st['vistas'])} vistas "
          f"y {_miles(st['likes'])} likes, pisos) arriba: " + "; ".join(_toma_txt(r) for r in st["arriba"]))
    if st["abajo"]:
        l1 += "; abajo: " + "; ".join(_toma_txt(r) for r in st["abajo"])
    l1 += "."
    redes = [f"{RED.get(r, r)} {_miles(x['media'])} de media (mediana {_miles(x['mediana'])}, {x['n']} lecturas)"
             for r, x in sorted(st["por_red"].items(), key=lambda y: -y[1]["media"])]
    l2 = f"- {d} {MARCA}: red y ritmo: " + ", ".join(redes)
    ret = st["retencion"]
    if ret.get("cortas") and ret.get("largas"):
        l2 += (f"; retención en Reels y TikTok: {ret['cortas'][0]} % en las de 14 s o menos ({ret['cortas'][1]}) "
               f"frente a {ret['largas'][0]} % en las más largas ({ret['largas'][1]})")
    elif ret:
        k, (p, n) = next(iter(ret.items()))
        l2 += f"; retención en Reels y TikTok: {p} % ({n} lecturas, sólo {'cortas' if k == 'cortas' else 'largas'})"
    l2 += "."
    horas = sorted(((h, x) for h, x in st["por_hora"].items() if h != "?"), key=lambda y: -y[1]["media"])
    fuentes = sorted(((s, x) for s, x in st["por_fuente"].items() if s != "?"), key=lambda y: -y[1]["media"])
    partes = []
    if horas:
        partes.append("mejores huecos " + ", ".join(f"{h} GT ({_miles(x['media'])}, {x['n']})" for h, x in horas[:2]))
        if len(horas) > 2:
            partes.append(f"peor {horas[-1][0]} GT ({_miles(horas[-1][1]['media'])}, {horas[-1][1]['n']})")
    if fuentes:
        partes.append("mejores fuentes " + ", ".join(f"{s} ({_miles(x['media'])})" for s, x in fuentes[:2]))
        if len(fuentes) > 2:
            partes.append(f"peor {fuentes[-1][0]} ({_miles(fuentes[-1][1]['media'])})")
    l3 = f"- {d} {MARCA}: hora y streamer: " + "; ".join(partes) + " (muestras chicas: por confirmar)."
    return [l1, l2, l3]


def aplicar_aprendizajes(lineas: list[str], propuesta: str | None, dia: date):
    """Las 3 líneas van antes de «## Reglas vigentes» (donde las dejaba la tarea de Claude) y la propuesta al final
    de «## Seguimiento». Re-correr el cierre del mismo día reemplaza sus propias líneas, no las duplica."""
    pref = f"- {dia.isoformat()} {MARCA}"
    pref_prop = f"- {dia.isoformat()} (propuesta, no aplicada; cierre sin Claude"

    def aplicar(texto: str | None) -> str | None:
        if texto is None:
            return None
        cuerpo = [l for l in texto.split("\n") if not l.startswith(pref) and not l.startswith(pref_prop)]
        try:
            i = cuerpo.index("## Reglas vigentes")
            while i > 0 and cuerpo[i - 1].strip() == "":
                i -= 1
            cuerpo[i:i] = lineas
        except ValueError:
            cuerpo += [""] + lineas
        if propuesta:
            while cuerpo and cuerpo[-1].strip() == "":
                cuerpo.pop()
            cuerpo.append(propuesta)
            cuerpo.append("")
        nuevo = "\n".join(cuerpo)
        return nuevo if nuevo != texto else None
    return aplicar


INSTRUCCION = """Eres el analista de la Granja de Clips (canal Guion Vivo: clips cortos de streamers de videojuegos en
YouTube Shorts, TikTok e Instagram Reels). Con las cifras del cierre de hoy (JSON) escribe, en español y con frases
cortas: una lección de una frase (qué funcionó o no, con números del JSON) y una propuesta de 1 a 3 puntos concretos
para mañana (gancho, duración, red, hora o fuente). No inventes cifras ni tomas que no estén en el JSON. No propongas
cambiar marca.yml, el estilo visual ni publicar a mano. Responde sólo JSON:
{"leccion": "...", "propuesta": ["...", "..."]}"""


def _propuesta_valida(d) -> bool:
    return (isinstance(d, dict) and isinstance(d.get("leccion"), str) and d["leccion"].strip() != ""
            and isinstance(d.get("propuesta"), list) and 1 <= len(d["propuesta"]) <= 3
            and all(isinstance(x, str) and x.strip() for x in d["propuesta"]))


def _limpio(texto: str, largo: int) -> str:
    return " ".join(str(texto).split())[:largo]


# ---------------------------------------------------------------- estado/cierre-diario.md

def aplicar_cierre(seccion: str, dia: date):
    def aplicar(texto: str | None) -> str | None:
        partes = (texto or "").split("\n## ")
        cuerpo = [p for p in partes[1:] if not p.startswith(f"{dia.isoformat()}\n")]
        nuevo = [seccion.strip("\n").removeprefix("## ")] + cuerpo
        salida = ENCABEZADO + "\n## " + "\n## ".join(s.strip("\n") + "\n" for s in nuevo[:DIAS_GUARDADOS])
        return salida if salida != texto else None
    return aplicar


def _vigilante_del_dia(raiz, dia: date) -> str:
    try:
        datos = json.loads(leer(raiz_repo(raiz) / "estado/vigilante.json") or "{}")
    except ValueError:
        return "sin dato"
    del_dia = [e for e in datos.get("entradas") or [] if str(e.get("cuando", "")).startswith(dia.isoformat())]
    if not del_dia:
        return "sin novedades"
    relanzadas = sum(1 for e in del_dia if e.get("estado") == "relanzada")
    problemas = [e.get("detalle", "") for e in del_dia if e.get("estado") == "problema"]
    texto = f"{relanzadas} relanzada(s), {len(problemas)} problema(s)"
    return texto + (": " + " | ".join(p[:140] for p in problemas[:3]) if problemas else "")


def _radar_del_dia(raiz, dia: date) -> str:
    try:
        datos = json.loads(leer(raiz_repo(raiz) / "estado/radar.json") or "{}")
    except ValueError:
        return "sin dato"
    return datos.get("resumen", "no corrió") if datos.get("fecha") == dia.isoformat() else "no corrió ese día"


def _minutos(raiz, dia: date) -> str:
    try:
        datos = json.loads(leer(raiz_repo(raiz) / "estado/actions-minutos.json") or "{}")
    except ValueError:
        return "sin dato"
    tabla = (datos.get("total_por_dia") or {})
    ayer = (dia - timedelta(days=1)).isoformat()
    x = tabla.get(ayer)
    if not isinstance(x, dict):
        return "sin dato"
    detalle = ", ".join(f"{k} {v}" for k, v in sorted((x.get("por_workflow") or {}).items(), key=lambda y: -y[1])[:4])
    return f"{x.get('total')} el {ayer} ({detalle}); repo público, sin tope"


def seccion_del_dia(dia: date, lista: list[dict], st: dict, fuentes_leidas: list[str], leccion: str, propuesta: str,
                    vigilante: str, radar: str, alertas: list[dict], minutos: str, ciclos: tuple[int, int]) -> str:
    del_dia = [f for f in lista if f.get("fecha") == dia.isoformat()]
    tomas = sorted({t for t in (_toma(f) for f in del_dia) if t is not None})
    por_red = {}
    for f in del_dia:
        por_red[f.get("plataforma")] = por_red.get(f.get("plataforma"), 0) + 1
    rango = f" ({tomas[0]:03d} a {tomas[-1]:03d})" if tomas else ""
    redes = ", ".join(f"{RED.get(r, r)} {n}" for r, n in sorted(por_red.items()) if r)
    vistas_red = " · ".join(f"{RED.get(r, r)} {_miles(x['media'] * x['n'])} ({x['n']} lecturas)"
                            for r, x in st["por_red"].items()) or "sin lecturas"
    arriba = _toma_txt(st["arriba"][0]) if st["arriba"] else "sin dato"
    abajo = _toma_txt(st["abajo"][0]) if st["abajo"] else "sin dato"
    alertas_txt = ", ".join(f"#{a.get('number')} {a.get('title', '')}" for a in alertas) or "ninguna"
    return "\n".join([
        f"## {dia.isoformat()}",
        "",
        f"- Tomas del día: {len(tomas)}{rango}" + (f" · posts: {redes}" if redes else "")
        + (f" · ciclos con toma: {ciclos[1]} de {ciclos[0]}" if ciclos[0] else ""),
        f"- Vistas de las 72 h (pisos): {vistas_red}; {_miles(st['likes'])} likes.",
        f"- Arriba: {arriba}. Abajo: {abajo}.",
        f"- Lecturas: {'; '.join(fuentes_leidas) or 'ninguna'}.",
        f"- Lección: {leccion}",
        f"- Propuesta (no aplicada): {propuesta}",
        f"- Vigilante: {vigilante}.",
        f"- Radar: {radar}",
        f"- Alertas rojas abiertas: {alertas_txt}.",
        f"- Minutos de Actions: {minutos}.",
        f"- Para el Cuartel: Diario {dia.isoformat()} · {len(tomas)} tomas · {_miles(st['vistas'])} vistas en 72 h · "
        f"alertas rojas: {len(alertas)}.",
        "",
    ])


def _ciclos(raiz, dia: date) -> tuple[int, int]:
    total = con = 0
    for linea in (leer(raiz_repo(raiz) / "registro.md") or "").splitlines():
        if linea.startswith(f"- {dia.isoformat()} ") and "· ciclo:" in linea:
            total += 1
            con += "programada" in linea
    return total, con


# ---------------------------------------------------------------- principal

def main(argv=None, raiz=None, entorno=None, ejecutor=subprocess.run, ahora: datetime | None = None, salida=print,
         transporte_buffer=None, abrir_youtube=urllib.request.urlopen, abrir_gemini=gemini.abrir_seguro) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dia", help="AAAA-MM-DD (por defecto: hoy desde las 23:00 GT; antes, ayer)")
    a = ap.parse_args(argv)
    entorno = os.environ if entorno is None else entorno
    raiz = raiz_repo(raiz)
    modo = interruptor.modo("cierre", raiz, entorno)
    t = interruptor.ahora_gt(ahora)
    ef = Efectos(modo, raiz, ejecutor, salida, entorno)
    dia = date.fromisoformat(a.dia) if a.dia else dia_a_cerrar(t, modo.cfg.get("hora", "23:00"))
    salida(f"Cierre {dia} · {t:%Y-%m-%d %H:%M} GT · modo {modo.etiqueta} ({modo.motivo})")
    automatico = interruptor.evento(entorno) in interruptor.EVENTOS_AUTOMATICOS
    if modo.activo and ya_cerrado(leer(raiz / RUTA_CIERRE), dia):
        salida(f"Cierre {dia}: ya estaba cerrado")
        return 0
    if not modo.activo and automatico and not a.dia:
        # Apagado, el disparo automático no gasta la cuota de Buffer, YouTube ni Gemini que usa la fábrica.
        salida(f"Cierre {dia}: ensayo automático: no se lee nada (para compararlo, lánzalo a mano en ensayo)")
        return 0

    fin = min(t, datetime.combine(dia, datetime.max.time(), tzinfo=interruptor.ZONA))
    # Métricas: 96 h, para que la lectura de las tomas de hace 72-96 h llene `vistas_72h`. Números del día: 72 h.
    inicio = fin - timedelta(hours=int(modo.cfg.get("ventana_horas", 96)))
    inicio_72 = fin - timedelta(hours=ESTADISTICAS_HORAS)
    reloj = gemini.Reloj(float(modo.cfg.get("presupuesto_s", 420)))
    texto_m = leer(raiz / "marcador.csv")
    lista = filas_marcador(texto_m)
    ventana = [f for f in lista if momento(f) and inicio <= momento(f) <= fin]
    leidas: list[str] = []
    lecturas: dict = {}

    # Buffer: TikTok, Reels y los Shorts que salieron por Buffer.
    buscados = {p for p in (post_buffer(f) for f in ventana) if p}
    clave = entorno.get("BUFFER_API_KEY", "")
    if buscados and clave:
        try:
            canales_cfg = cargar_yaml("config/canales.yml", raiz) or {}
            canales = [c["buffer_channel_id"] for c in canales_cfg.values() if isinstance(c, dict) and c.get("buffer_channel_id")]
            org = next(c["buffer_org_id"] for c in canales_cfg.values() if isinstance(c, dict) and c.get("buffer_org_id"))
            leido, notas = leer_buffer(clave, org, canales, inicio - timedelta(hours=1), fin, buscados,
                                       transporte_buffer, int(modo.cfg.get("max_llamadas_buffer", 6)))
            lecturas.update(leido)
            ultima = max((x.leido for x in leido.values()), default=None)
            leidas.append(f"Buffer {len(set(leido) & buscados)} de {len(buscados)} posts del marcador"
                          + (f" (hasta {ultima.astimezone(timezone.utc):%d %b %H:%MZ})" if ultima else "")
                          + (f"; {'; '.join(notas)}" if notas else ""))
        except (ErrorLectura, red.ErrorRed, StopIteration, KeyError, OSError, ValueError, yaml.YAMLError) as e:
            leidas.append(f"Buffer sin lectura ({str(e)[:120] or type(e).__name__})")
    elif buscados:
        leidas.append("Buffer sin lectura (falta BUFFER_API_KEY)")

    # YouTube: los Shorts subidos directo (sólo los que ya salieron).
    publicados = {}
    for f in ventana:
        vid = video_youtube(f) if f.get("plataforma") == "shorts" else None
        if vid and momento(f) <= t:
            publicados[vid] = momento(f)
    if publicados:
        leido, notas = leer_youtube(sorted(publicados), publicados, t, entorno, abrir_youtube)
        lecturas.update(leido)
        leidas.append(f"YouTube {len(leido)} de {len(publicados)} videos" + (f"; {'; '.join(notas)}" if notas else ""))

    cambios = calcular_cambios(lista, lecturas, dia, inicio, fin)
    nuevo_m = aplicar_marcador(cambios)(texto_m)
    lista_nueva = filas_marcador(nuevo_m) if nuevo_m else lista
    st = estadisticas(lista_nueva, inicio_72, fin)
    lineas = lineas_aprendizajes(st, dia)

    # Lenguaje: lección y propuesta con Gemini; si no hay cupo, «sin lectura hoy».
    leccion = propuesta = "sin lectura hoy"
    linea_prop = None
    if not st["lecturas"]:
        leccion = propuesta = "sin lectura hoy (no hay lecturas nuevas)"
    elif gemini.cupo_en_pausa(raiz):
        leccion = propuesta = "sin lectura hoy (Gemini en pausa por cuota)"
    else:
        datos = json.dumps({k: st[k] for k in ("tomas", "lecturas", "vistas", "likes", "por_red", "por_hora",
                                              "retencion", "arriba", "abajo")}, ensure_ascii=False)
        r, modelo, notas = gemini.pedir_json(INSTRUCCION, datos, list(modo.gemini.get("modelos") or []),
                                             entorno.get("GEMINI_API_KEY", ""), _propuesta_valida, abrir_gemini,
                                             float(modo.gemini.get("tiempo_s", 60)), reloj)
        if r:
            leccion = _limpio(r["leccion"], 400)
            puntos = [_limpio(x, 300) for x in r["propuesta"]]
            propuesta = " ".join(f"({i}) {p}" for i, p in enumerate(puntos, 1)) + f" [Gemini {modelo}]"
            linea_prop = (f"- {dia.isoformat()} (propuesta, no aplicada; cierre sin Claude, Gemini {modelo}): "
                          + " ".join(f"({i}) {p}" for i, p in enumerate(puntos, 1)) + f" Lección: {leccion}")
        else:
            leccion = propuesta = f"sin lectura hoy ({gemini.motivo_corto(notas)})"

    gh = GitHub(repo_de(entorno), ejecutor)
    try:
        alertas = gh.issues_abiertos("alerta-roja")
    except (subprocess.SubprocessError, OSError, ValueError):
        alertas = []
    if modo.activo:
        # La fábrica guarda el marcador al final de su corrida: con una en curso, el cierre espera a la siguiente.
        try:
            en_curso = [c for c in gh.corridas("fabrica.yml", 5) if c.get("status") in EN_CURSO]
        except (subprocess.SubprocessError, OSError, ValueError):
            en_curso = [{"id": "sin dato"}]
        if en_curso:
            salida(f"Cierre {dia}: hay una corrida de la fábrica en curso ({en_curso[0].get('id')}); "
                   "cierro al terminar la siguiente")
            ef.resumen(f"Cierre diario {dia}", ["fábrica en curso: no se escribe; se cierra en la próxima corrida"])
            return 0
    seccion = seccion_del_dia(dia, lista_nueva, st, leidas, leccion, propuesta, _vigilante_del_dia(raiz, dia),
                              _radar_del_dia(raiz, dia), alertas, _minutos(raiz, dia), _ciclos(raiz, dia))
    def fabrica_en_curso() -> str | None:
        try:
            vivas = [c for c in gh.corridas("fabrica.yml", 5) if c.get("status") in EN_CURSO]
        except (subprocess.SubprocessError, OSError, ValueError):
            return "no se pudo mirar si la fábrica está corriendo"
        return f"hay una corrida de la fábrica en curso ({vivas[0].get('id')})" if vivas else None

    resultado = ef.guardar_seguro([
        Cambio("marcador.csv", recalcular_marcador(lecturas, dia, inicio, fin), f"métricas de {len(cambios)} filas"),
        Cambio("aprendizajes.md", aplicar_aprendizajes(lineas, linea_prop, dia), "3 líneas y la propuesta"),
        Cambio(RUTA_CIERRE, aplicar_cierre(seccion, dia), "resumen del día para el Cuartel General"),
    ], f"cierre {dia}: métricas y aprendizajes (sin Claude)", antes_de_subir=fabrica_en_curso)
    tomas_dia = len({f.get("toma") for f in lista if f.get("fecha") == dia.isoformat()})
    salida(f"Cierre {dia}: {tomas_dia} tomas, {_miles(st['vistas'])} vistas, {RUTA_CIERRE} ({resultado})")
    ef.resumen(f"Cierre diario {dia}", [f"filas del marcador con lectura nueva: {len(cambios)}", *leidas,
                                        f"lección: {leccion}", f"propuesta: {propuesta}", resultado])
    return 1 if ef.grave else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
