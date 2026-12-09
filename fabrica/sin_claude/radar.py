"""Radar sin Claude: reemplaza la tarea «Clips · Radar diario de campañas y streamers» (Kevin, «Migra y apaga»).

Corre una vez al día, al terminar la primera corrida de la fábrica desde las 10:00 GT (y con cron de respaldo):
1. Campañas: el tablero de OpenClip (markdown, se lee con código) y las páginas públicas de Content Rewards y Clipeamos
   (los ids de campaña y lo que traen las tarjetas, con código; si faltan títulos o cifras, los completa Gemini; sin
   cupo, «sin lectura hoy» para esa página). Nuevas = no están en `fuentes-candidatas.md`, `fuentes.yml` ni en lo
   ya visto (`estado/radar.json`). Cerradas = dos días sin aparecer en una fuente que sí se leyó.
2. Streamers: los nuevos de `estado/fichas-t.yml` (los encuentra el buscador T de la fábrica con la API de Twitch).
3. Reclamos: ya no hay búsqueda web gratis con Gemini (los modelos 3.x no tienen búsqueda de Google en el nivel
   gratis); se listan los retiros propios de `retiros.md`. `config/vetados.yml` no se toca solo.
4. Top 5 por tarifa × presupuesto que queda (GTA 6 arriba a igualdad) y sección del día en `fuentes-candidatas.md`.
5. Aviso a Kevin: un issue con la etiqueta `radar` (uno al día como mucho) si aparece una campaña nueva que encaja.
No se une a campañas ni crea cuentas: eso lo hace Kevin.

Uso: python -m fabrica.sin_claude.radar [--forzar]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

import yaml

from .. import red
from ..config import raiz_repo
from . import gemini, interruptor
from .efectos import Cambio, Efectos, leer
from .github import GitHub, repo as repo_de

RUTA_ESTADO = "estado/radar.json"
RUTA_CANDIDATAS = "fuentes-candidatas.md"
RE_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
RE_CAMPANA_CR = re.compile(r"/c/campaigns/(" + RE_UUID.pattern + r")")
# Un elemento de la lista: la línea es sólo el enlace, con número y encabezado opcionales («1. ### [Título](url)»).
# El texto del enlace admite un nivel de corchetes («[ISSUES [GTA EDITS]](url)») y corchetes escapados.
TEXTO_ENLACE = r"(?:\\.|[^\[\]\n\\]|\[[^\[\]\n]*\])+"
RE_ITEM = re.compile(r"^[ \t]*(?:\d+\.[ \t]+)?(?:#{2,4}[ \t]*)?(?:\d+\.[ \t]+)?\*{0,2}\[(?P<titulo>" + TEXTO_ENLACE
                     + r")\]\((?P<url>https?://[^)\s]+)\)\*{0,2}[ \t]*$", re.M)
RE_ENLACE = re.compile(r"\[(" + TEXTO_ENLACE + r")\]\(https?://")
RE_REVISADO = re.compile(r"Checked (\d{1,2} \w+ \d{4}(?:, \d{1,2}:\d{2} UTC)?)")
UA = "Mozilla/5.0 (compatible; GuionVivoRadar/1.0; +https://github.com/ksflores-cmyk/granja-clips)"
TOPE_BYTES = 3_000_000
DIAS_CIERRE = 2
DIAS_OLVIDO = 30


# ---------------------------------------------------------------- lectura de páginas

def traer(url: str, transporte=None) -> str:
    transporte = transporte or red.transporte_urllib
    estado, _, datos = red.solicitar(transporte, "GET", url, {"User-Agent": UA, "Accept": "text/html,text/markdown,*/*"},
                                     tiempo=30)
    if estado != 200:
        raise red.ErrorRed(f"GET {red.ruta_de(url)}: código {estado}")
    return datos[:TOPE_BYTES].decode("utf-8", errors="replace")


def dinero(texto: str | None) -> float | None:
    m = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s*([kKmM])?\b", texto or "")
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return v * {"k": 1e3, "m": 1e6}.get((m.group(2) or "").lower(), 1)


def limpiar_titulo(titulo: str) -> str:
    return " ".join(re.sub(r"\\([\[\]\\*_`])", r"\1", html.unescape(titulo)).split())


def _norm(titulo: str) -> str:
    return " ".join(re.sub(r"[^\w\[\]$ ]+", " ", limpiar_titulo(titulo).lower()).split())


def id_de(titulo: str, url: str) -> str:
    m = RE_UUID.search(url or "")
    if m and "contentrewards" in (url or ""):
        return f"cr:{m.group(0)}"
    if m and "clipster" in (url or ""):
        return f"cs:{m.group(0)}"
    return f"t:{_norm(titulo)}"


def parse_openclip(md: str, fuente: str = "openclip", juego: str | None = None) -> tuple[str | None, list[dict]]:
    """(fecha revisada, campañas) del tablero en markdown de OpenClip."""
    inicio = 0
    m_h = re.search(r"^##\s+Open .*campaigns.*$", md, re.M | re.I)
    if m_h:
        inicio = m_h.end()
    resto = md[inicio:]
    m_r = RE_REVISADO.search(resto)
    items = list(RE_ITEM.finditer(resto))
    campanas = []
    for i, m in enumerate(items):
        bloque = resto[m.end(): items[i + 1].start() if i + 1 < len(items) else len(resto)]
        if "\n## " in bloque:                              # fin de la lista
            bloque = bloque.split("\n## ", 1)[0]
        c = {"id": id_de(m["titulo"], m["url"]), "titulo": limpiar_titulo(m["titulo"]), "url": m["url"],
             "fuente": fuente, "juego": juego, "plataforma": None, "redes": None, "clippers": None, "tarifa": None,
             "pozo": None, "usado": None, "total": None, "tope": None}
        for linea in (x.strip(" -*\t") for x in bloque.splitlines()):
            low = linea.lower()
            if low.startswith("pays:"):
                t = re.search(r"\$([\d.]+)\s*per\s*1k", linea, re.I)
                c["tarifa"] = float(t.group(1)) if t else None
                if "pool" in low:
                    c["pozo"] = dinero(linea)
            elif low.startswith("per clip:"):
                c["tope"] = linea.split(":", 1)[1].strip()[:80]
            elif low.startswith("budget used:"):
                b = re.search(r"(\$[\d.,]+\s*[kKmM]?)\s+of\s+(\$[\d.,]+\s*[kKmM]?)", linea)
                if b:
                    c["usado"], c["total"] = dinero(b.group(1)), dinero(b.group(2))
            elif "·" in linea and c["plataforma"] is None:
                partes = [p.strip() for p in linea.split("·")]
                c["plataforma"] = partes[0]
                for p in partes[1:]:
                    n = re.match(r"([\d,]+)\s+clippers?", p)
                    if n:
                        c["clippers"] = int(n.group(1).replace(",", ""))
                    elif c["redes"] is None:
                        c["redes"] = p
        campanas.append(c)
    return (m_r.group(1) if m_r else None), campanas


class _Anclas(HTMLParser):
    """Texto de la página y, por cada enlace a /c/campaigns/<id>, el texto de su tarjeta."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texto: list[str] = []
        self.tarjetas: dict[str, list[str]] = {}
        self._pila: list[str | None] = []
        self._omitir = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._omitir += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            m = RE_CAMPANA_CR.search(href)
            self._pila.append(m.group(1) if m else None)
            if m:
                self.tarjetas.setdefault(m.group(1), [])
        if tag in ("p", "div", "li", "h1", "h2", "h3", "h4", "br", "tr", "section", "article"):
            self.texto.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._omitir:
            self._omitir -= 1
        if tag == "a" and self._pila:
            self._pila.pop()

    def handle_data(self, data):
        if self._omitir:
            return
        t = " ".join(data.split())
        if not t:
            return
        self.texto.append(t + " ")
        for cid in self._pila:
            if cid:
                self.tarjetas[cid].append(t)


# Trozos de una tarjeta que son sólo cifras («$433», «/$12.6K», «$1.50/1K») y etiquetas de tipo de campaña.
RE_SOLO_CIFRAS = re.compile(r"^[\s/$\d.,KkM]+$")
RE_POZO = re.compile(r"^\$[\d.,]+\s*[KkM]?\s*pool\b", re.I)
ETIQUETAS = {"bounty", "verified", "reach", "clipping", "pool", "new", "live", "hot", "trending", "featured", "ugc",
             "ended", "paused", "ending soon", "music", "logo", "edits", "sound", "song", "gaming", "streamer"}


def _tarjeta(cid: str, partes: list[str], fuente: str, juego: str | None) -> dict:
    partes = [x.strip() for x in partes if x and x.strip()]
    cifras = [x for x in partes if RE_SOLO_CIFRAS.match(x) and re.search(r"[\d$]", x)]
    texto = [x for x in partes if x not in cifras]
    etiquetas = [x for x in texto if x.lower() in ETIQUETAS]
    candidatos = [x for x in texto if x not in etiquetas and not RE_POZO.match(x)]
    plano = " ".join(partes)
    par = re.search(r"(\$[\d.,]+\s*[KkM]?)\s*/\s*(\$[\d.,]+\s*[KkM]?)", plano)
    tarifa = re.search(r"\$([\d.]+)\s*/\s*1K", plano, re.I)
    pozo = next((dinero(x) for x in texto if RE_POZO.match(x)), None)
    return {"id": f"cr:{cid}", "titulo": max(candidatos, key=len)[:160] if candidatos else "",
            "url": f"https://contentrewards.com/c/campaigns/{cid}", "fuente": fuente, "juego": juego,
            "plataforma": "Content Rewards", "redes": None, "clippers": None, "etiquetas": etiquetas,
            "tarifa": float(tarifa.group(1)) if tarifa else None, "pozo": pozo,
            "usado": dinero(par.group(1)) if par else None, "total": dinero(par.group(2)) if par else None,
            "tope": None}


def parse_pagina(contenido: str, url_base: str, fuente: str, juego: str | None = None) -> tuple[list[dict], str]:
    """(campañas con lo que traigan sus tarjetas, texto de la página para Gemini). Sólo código."""
    p = _Anclas()
    try:
        p.feed(contenido)
    except Exception:  # noqa: BLE001 — HTML roto: lo leído vale
        pass
    # Las campañas son los enlaces de la página; sólo si no hay ninguno (página armada con JavaScript) se toman los ids
    # que aparezcan en el código, sin título ni cifras.
    ids = list(p.tarjetas) or list(dict.fromkeys(RE_CAMPANA_CR.findall(contenido)))
    campanas = [_tarjeta(cid, p.tarjetas.get(cid, []), fuente, juego) for cid in ids]
    return campanas, " ".join("".join(p.texto).split())


INSTRUCCION_PAGINA = """Este es el texto de una página pública de campañas de clipping (pagan por cada 1000 vistas de
clips cortos). Extrae las campañas que se ven. Para cada una: "titulo", "url" (completa si aparece; si no, null),
"tarifa_por_mil" (número en dólares o null), "usado" y "total" (dólares del presupuesto, o null), "juego_o_tema" (o
null). No inventes: lo que no aparezca, null. Responde sólo JSON: {"campanas": [ ... ]}"""


def _extraccion_valida(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("campanas"), list) and all(
        isinstance(c, dict) and isinstance(c.get("titulo"), str) for c in d["campanas"])


def _num(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def completar_con_gemini(campanas: list[dict], texto: str, fuente: str, juego: str | None, modo, clave: str,
                         abrir, reloj=None) -> tuple[list[dict], str]:
    """Si a las tarjetas les faltan títulos o cifras (o no hay ninguna), Gemini lee el texto. Devuelve (campañas, nota)."""
    faltan = [c for c in campanas if not c["titulo"] or (c["usado"] is None and c["pozo"] is None)]
    if campanas and len(faltan) * 2 < len(campanas):
        return campanas, "leída con código"
    r, modelo, notas = gemini.pedir_json(INSTRUCCION_PAGINA, texto, list(modo.gemini.get("modelos") or []), clave,
                                         _extraccion_valida, abrir, float(modo.gemini.get("tiempo_s", 60)), reloj)
    if not r:
        return campanas, f"sin lectura hoy de títulos y cifras ({gemini.motivo_corto(notas)})"
    por_id = {c["id"]: c for c in campanas}
    for x in r["campanas"]:
        url = x.get("url") or ""
        m = RE_UUID.search(url)
        cid = f"cr:{m.group(0)}" if m else f"t:{_norm(x['titulo'])}"
        c = por_id.get(cid)
        if c is None:
            if not m and not campanas:              # sin ids en la página: lo que diga el modelo, marcado como tal
                c = {"id": cid, "titulo": "", "url": url or None, "fuente": fuente, "juego": juego,
                     "plataforma": None, "redes": None, "clippers": None, "tarifa": None, "pozo": None,
                     "usado": None, "total": None, "tope": None, "solo_modelo": True}
                por_id[cid] = c
            else:
                continue                             # un id que el código no vio en la página: no se cree
        c["titulo"] = c["titulo"] or " ".join(str(x["titulo"]).split())[:120]
        c["tarifa"] = c["tarifa"] if c["tarifa"] is not None else _num(x.get("tarifa_por_mil"))
        c["usado"] = c["usado"] if c["usado"] is not None else _num(x.get("usado"))
        c["total"] = c["total"] if c["total"] is not None else _num(x.get("total"))
        c["juego"] = c["juego"] or (str(x.get("juego_o_tema"))[:40] if x.get("juego_o_tema") else None)
    return list(por_id.values()), f"títulos y cifras con Gemini {modelo}"


# ---------------------------------------------------------------- lo ya conocido

def conocidos(raiz) -> tuple[set[str], set[str]]:
    """(ids de Content Rewards, títulos normalizados) que ya están en fuentes-candidatas.md o fuentes.yml."""
    texto = (leer(raiz / RUTA_CANDIDATAS) or "") + "\n" + (leer(raiz / "fuentes.yml") or "")
    ids = {f"cr:{x}" for x in RE_UUID.findall(texto)}
    titulos = {f"t:{_norm(t)}" for t in RE_ENLACE.findall(texto) if 3 < len(t) <= 160}
    return ids, titulos


def valor(c: dict) -> float | None:
    if c.get("tarifa") is None or c.get("usado") is None or c.get("total") is None:
        return None
    return c["tarifa"] * max(0.0, c["total"] - c["usado"])


def queda(c: dict) -> float | None:
    return None if c.get("usado") is None or c.get("total") is None else max(0.0, c["total"] - c["usado"])


def excluida_plataforma(c: dict, plataformas: list[str]) -> str | None:
    p = (c.get("plataforma") or "").strip().lower()
    return next((x for x in plataformas if p and str(x).strip().lower() == p), None)


def excluida(c: dict, palabras: list[str]) -> str | None:
    """La primera palabra de la lista que aparece en el título o en las etiquetas de la tarjeta como palabra suelta
    («bet» no excluye «Better»)."""
    titulo = " ".join([c.get("titulo") or "", *(c.get("etiquetas") or [])])
    for p in palabras:
        p = str(p or "").strip()
        if p and re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", titulo, re.I):
            return p
    return None


# Un título en otro alfabeto (cirílico, hebreo, árabe, devanagari, tailandés, japonés, chino, coreano) pide otro idioma.
RE_OTRA_ESCRITURA = re.compile("[\u0400-\u04FF\u0590-\u05FF\u0600-\u06FF\u0900-\u097F\u0E00-\u0E7F"
                               "\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]")


def otro_idioma(c: dict, palabras: list[str]) -> str | None:
    """El canal es en español: una campaña que pide otro idioma (una palabra de idioma en el título o en las etiquetas,
    o el título en otro alfabeto). Sin marca de idioma, entra."""
    if RE_OTRA_ESCRITURA.search(c.get("titulo") or "") or excluida(c, palabras):
        return "otro idioma"
    return None


def descartada(c: dict, descartes: dict) -> str | None:
    """Descartada a mano por su brief (que el radar no lee): por id (`cr:<uuid>`), por uuid suelto o por título."""
    uuid = RE_UUID.search(c.get("id") or "")
    titulo = _norm(c.get("titulo") or "")
    for clave, motivo in (descartes or {}).items():
        clave = str(clave or "").strip()
        if clave and (clave == c.get("id") or (uuid and uuid.group(0) in clave) or _norm(clave) == titulo):
            return f"descartada ({str(motivo or 'a mano').split(';')[0].strip()})"
    return None


def es_gta(c: dict) -> bool:
    return bool(re.search(r"gta|grand theft", f"{c.get('juego') or ''} {c.get('titulo') or ''}", re.I))


# Señales de campaña de canción en el título (sin modelo): «ft.», «feat.», «'Tema' by Artista», «official audio»…
RE_CANCION = re.compile(r"(?<!\w)(ft|feat)\.?\s|['\"‘“][^'\"’”]{2,60}['\"’”]\s+by\s|\b(official audio|lyrics|remix|"
                        r"single|album|soundtrack)\b", re.I)


def es_juego(c: dict, palabras: list[str]) -> bool:
    """De videojuegos o de streamers de juegos. Manda lo que dijo Gemini (`tema`); sin eso: GTA, una fuente de juego o
    una palabra de juego en el título o en las etiquetas."""
    if c.get("tema"):
        return c["tema"] == "juego"
    if es_gta(c):
        return True
    texto = " ".join([c.get("titulo") or "", c.get("juego") or "", *(c.get("etiquetas") or [])])
    return any(re.search(r"(?<!\w)" + re.escape(str(p).strip()) + r"(?!\w)", texto, re.I) for p in palabras if p)


INSTRUCCION_TEMAS = """Estas son campañas de clipping (pagan por vistas de clips cortos), numeradas, con su título.
Clasifica cada número: "juego" si es de un videojuego o de un streamer o creador de videojuegos; "musica" si es para
promocionar una canción, un artista o un sonido (aunque use clips de un juego); "otro" para marcas de otra cosa,
pódcasts, trading, apuestas o productos. Si no se puede saber por el título, no lo incluyas. Responde sólo JSON con
los números: {"juego": [1, 4], "musica": [2], "otro": [3]}"""


def _temas_validos(d) -> bool:
    return isinstance(d, dict) and all(isinstance(d.get(k, []), list) for k in ("juego", "musica", "otro"))


def _indice(x) -> int | None:
    m = re.search(r"\d+", str(x))
    return int(m.group(0)) if m else None


def clasificar_temas(campanas: list[dict], modo, clave: str, abrir, reloj=None) -> str:
    """Una llamada a Gemini: marca `tema` (juego, musica u otro) en las campañas que reconoce. Devuelve una nota.
    Se mandan numeradas (los modelos -lite copian mal los ids largos) y sólo vale un número de la lista."""
    if not campanas:
        return ""
    elegidas = sorted(campanas, key=lambda c: -(valor(c) or 0))[:80]
    lista = "\n".join(f"{i}. {c.get('titulo') or ''}" for i, c in enumerate(elegidas, 1))
    r, modelo, notas = gemini.pedir_json(INSTRUCCION_TEMAS, lista, list(modo.gemini.get("modelos") or []), clave,
                                         _temas_validos, abrir, float(modo.gemini.get("tiempo_s", 60)), reloj)
    if not r:
        return f"temas sin clasificar: sin lectura hoy ({gemini.motivo_corto(notas)})"
    cuenta = {"juego": 0, "musica": 0, "otro": 0}
    for tema in cuenta:
        for x in r.get(tema) or []:
            i = _indice(x)
            c = elegidas[i - 1] if i is not None and 1 <= i <= len(elegidas) else None
            if c is not None and not c.get("tema"):
                c["tema"] = tema
                cuenta[tema] += 1
    return (f"temas según Gemini {modelo}: {cuenta['juego']} de juegos, {cuenta['musica']} de canciones, "
            f"{cuenta['otro']} de otros temas, de {len(elegidas)}")


def _usd(v: float | None) -> str:
    return "sin dato" if v is None else f"{v:,.0f}".replace(",", " ")


def linea_campana(c: dict) -> str:
    q = queda(c)
    tarifa = f"US${c['tarifa']:.2f}/mil" if c.get("tarifa") is not None else ("pozo" if c.get("pozo") else "tarifa sin dato")
    return (f"[{c.get('titulo') or 'sin título'}]({c.get('url') or ''}) · {tarifa} · queda "
            f"{'US$' + _usd(q) if q is not None else 'sin dato'} · {c.get('juego') or 'juego sin dato'}")


# ---------------------------------------------------------------- escribir

def seccion_top(dia: date, top: list[dict], fuentes_txt: list[str]) -> str:
    filas = ["| # | Campaña | Tarifa × queda (US$) | Juego | Redes | Aviso |", "|---|---|---|---|---|---|"]
    for i, c in enumerate(top, 1):
        filas.append(f"| {i} | [{c['titulo']}]({c['url']}) | {c['tarifa']:.2f} × {_usd(queda(c))} = {_usd(valor(c))} | "
                     f"{c.get('juego') or 'sin dato'} | {c.get('redes') or 'sin dato'} | "
                     f"{c.get('fuente')}; "
                     + ("sin verificar: sólo la vio Gemini; " if c.get("solo_modelo") else "")
                     + "reglas sin leer (radar sin Claude) |")
    if not top:
        filas.append("| — | ninguna con tarifa y presupuesto legibles hoy | — | — | — | — |")
    return "\n".join([
        f"## Top 5 de hoy ({dia.isoformat()}), ordenado por tarifa × presupuesto que queda",
        "",
        "Lo escribe el radar sin Claude (`.github/workflows/radar.yml`). Fuentes: " + "; ".join(fuentes_txt)
        + ". Sin las que chocan con la marca por el título (logo, canción, IA, apuestas, producto). A igualdad, GTA 6 "
          "arriba. Las reglas de cada campaña no se leen: hay que abrir el brief antes de unirse.",
        "",
        *filas,
        "",
    ])


def aplicar_candidatas(top_txt: str | None, radar_txt: str, dia: date):
    def aplicar(texto: str | None) -> str | None:
        if texto is None:
            return None
        nuevo = texto
        m = re.search(r"^## Top 5 de hoy.*?(?=^## )", nuevo, re.S | re.M)
        if top_txt is None:
            pass
        elif m:
            nuevo = nuevo[:m.start()] + top_txt + "\n" + nuevo[m.end():]
        else:
            i = nuevo.find("\n## ")
            nuevo = (nuevo[:i + 1] + top_txt + "\n" + nuevo[i + 1:]) if i >= 0 else nuevo + "\n" + top_txt
        cab = f"## Radar del {dia.isoformat()} (sin Claude)"
        partes = nuevo.split("\n" + cab + "\n")
        if len(partes) > 1:                          # re-correr el mismo día reemplaza su sección
            resto = partes[1]
            j = resto.find("\n## ")
            nuevo = partes[0] + (resto[j:] if j >= 0 else "\n")
        nuevo = nuevo.rstrip("\n") + "\n\n" + radar_txt.strip("\n") + "\n"
        return nuevo if nuevo != texto else None
    return aplicar


def aplicar_estado(estado: dict):
    def aplicar(texto: str | None) -> str | None:
        nuevo = json.dumps(estado, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
        return nuevo if nuevo != texto else None
    return aplicar


def retiros_recientes(raiz, dia: date) -> list[str]:
    filas = []
    for linea in (leer(raiz / "retiros.md") or "").splitlines():
        m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|(.+)\|\s*$", linea)
        try:
            reciente = bool(m) and date.fromisoformat(m.group(1)) >= dia - timedelta(days=7)
        except ValueError:
            reciente = False
        if reciente:
            filas.append(f"{m.group(1)}: " + " · ".join(x.strip() for x in m.group(2).split("|") if x.strip())[:160])
    return filas


def streamers_t(raiz) -> list[dict]:
    try:
        datos = yaml.safe_load(leer(raiz / "estado/fichas-t.yml") or "[]") or []
    except yaml.YAMLError:
        return []
    return [f for f in datos if isinstance(f, dict) and f.get("twitch_login")]


def sin_menciones(texto: str) -> str:
    """Rompe «@usuario» con un carácter invisible para que GitHub no notifique a nadie (sin tocar URLs ni correos)."""
    return re.sub(r"(?<![\w/.])@(?=\w)", "@\u2060", texto)


def _dia_gt(texto) -> date | None:
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00")).astimezone(interruptor.ZONA).date()
    except ValueError:
        return None


# ---------------------------------------------------------------- principal

def main(argv=None, raiz=None, entorno=None, ejecutor=subprocess.run, ahora: datetime | None = None, salida=print,
         transporte_web=None, abrir_gemini=gemini.abrir_seguro) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--forzar", action="store_true", help="corre aunque ya haya corrido hoy (en activo, re-escribe)")
    a = ap.parse_args(argv)
    entorno = os.environ if entorno is None else entorno
    raiz = raiz_repo(raiz)
    modo = interruptor.modo("radar", raiz, entorno)
    t = interruptor.ahora_gt(ahora)
    dia = t.date()
    ef = Efectos(modo, raiz, ejecutor, salida, entorno)
    salida(f"Radar {dia} · {t:%H:%M} GT · modo {modo.etiqueta} ({modo.motivo})")
    try:
        previo = json.loads(leer(raiz / RUTA_ESTADO) or "{}")
    except ValueError:
        previo = {}
    if not isinstance(previo, dict):
        previo = {}
    automatico = interruptor.evento(entorno) in interruptor.EVENTOS_AUTOMATICOS
    hora = interruptor.hora_de(modo.cfg.get("hora"), "10:00")
    if modo.activo and not a.forzar:
        if previo.get("fecha") == dia.isoformat():
            salida(f"Radar {dia}: ya corrió hoy")
            return 0
        if automatico and t.time() < hora:
            salida(f"Radar {dia}: antes de las {hora:%H:%M} GT; corre más tarde")
            return 0
    if not modo.activo and automatico and not interruptor.en_hora_de_ensayo(t, modo.cfg.get("hora", "10:00")):
        salida(f"Radar {dia}: ensayo fuera de su hora ({hora:%H:%M} GT): no se lee nada")
        return 0

    # Apagado, el disparo automático no gasta la cuota de Gemini que usa la fábrica (las páginas sí se leen).
    clave = "" if (not modo.activo and automatico) else entorno.get("GEMINI_API_KEY", "")
    gemini_pausa = gemini.cupo_en_pausa(raiz)
    reloj = gemini.Reloj(float(modo.cfg.get("presupuesto_s", 480)))          # el job tiene 12 min
    campanas: dict[str, dict] = {}
    leidas_ok: set[str] = set()
    fuentes_txt: list[str] = []
    for f in modo.cfg.get("fuentes") or []:
        if not isinstance(f, dict) or not str(f.get("url", "")).startswith("https://"):
            continue
        fid, juego = str(f.get("id") or f["url"]), f.get("juego")
        try:
            contenido = traer(f["url"], transporte_web)
        except (red.ErrorRed, OSError, ValueError) as e:
            fuentes_txt.append(f"{fid}: sin lectura ({str(e)[:80]})")
            continue
        if f.get("tipo") == "openclip":
            revisado, lista = parse_openclip(contenido, fid, juego)
            nota = f"{len(lista)} campañas" + (f", revisado {revisado}" if revisado else "")
            if not lista:
                fuentes_txt.append(f"[{fid}]({f['url']}): sin campañas legibles (¿cambió el formato?)")
                continue
        else:
            lista, texto = parse_pagina(contenido, f["url"], fid, juego)
            if gemini_pausa:
                nota = f"{len(lista)} ids; sin lectura hoy de títulos y cifras (Gemini en pausa por cuota)"
            else:
                lista, como = completar_con_gemini(lista, texto, fid, juego, modo, clave, abrir_gemini, reloj)
                nota = f"{len(lista)} campañas; {como}"
            if not lista:                            # página sin campañas legibles: no cuenta como leída
                fuentes_txt.append(f"[{fid}]({f['url']}): sin campañas legibles")
                continue
        leidas_ok.add(fid)
        fuentes_txt.append(f"[{fid}]({f['url']}): {nota}")
        for c in lista:
            previa = campanas.get(c["id"])
            if previa is None:
                campanas[c["id"]] = c
            else:                                    # la misma campaña en dos fuentes: se completan los huecos
                for k, v in c.items():
                    if previa.get(k) in (None, "") and v not in (None, ""):
                        previa[k] = v

    if not leidas_ok and t.hour < 18 and not a.forzar:
        salida(f"Radar {dia}: sin lectura hoy de ninguna fuente ({'; '.join(fuentes_txt)}); se reintenta en la "
               "próxima corrida de la fábrica (hasta las 18:00 GT)")
        ef.resumen(f"Radar {dia}", fuentes_txt + ["sin lectura de ninguna fuente: no se escribe nada; se reintenta"])
        return 0

    ids_conocidos, titulos_conocidos = conocidos(raiz)
    vistas_antes = previo.get("campanas") if isinstance(previo.get("campanas"), dict) else {}
    linea_base = not vistas_antes
    palabras = list(modo.cfg.get("excluir_palabras") or [])
    plataformas_fuera = list(modo.cfg.get("excluir_plataformas") or [])
    palabras_juego = list(modo.cfg.get("palabras_juego") or [])
    idiomas_fuera = list(modo.cfg.get("excluir_idiomas") or [])
    descartes = modo.cfg.get("descartadas") if isinstance(modo.cfg.get("descartadas"), dict) else {}

    def motivo_fuera(c: dict) -> str | None:
        if c.get("tema") == "musica" or RE_CANCION.search(c.get("titulo") or ""):
            return "canción"
        return (descartada(c, descartes) or excluida(c, palabras) or excluida_plataforma(c, plataformas_fuera)
                or otro_idioma(c, idiomas_fuera))

    nuevas = [c for c in campanas.values()
              if c["id"] not in vistas_antes and c["id"] not in ids_conocidos and c["id"] not in titulos_conocidos
              and f"t:{_norm(c.get('titulo') or '')}" not in titulos_conocidos]
    cerradas = []
    estado_campanas = {}
    for cid, d in vistas_antes.items():
        if not isinstance(d, dict):
            continue
        visto = d.get("ultimo_visto") or ""
        if cid in campanas:
            continue
        try:
            dias_fuera = (dia - date.fromisoformat(visto)).days
        except ValueError:
            dias_fuera = DIAS_OLVIDO
        if dias_fuera >= DIAS_OLVIDO:
            continue                                 # se olvida
        if d.get("fuente") in leidas_ok and dias_fuera >= DIAS_CIERRE and not d.get("cerrada"):
            cerradas.append(d)
            d = {**d, "cerrada": dia.isoformat()}
        estado_campanas[cid] = d
    for cid, c in campanas.items():
        antes = vistas_antes.get(cid) if isinstance(vistas_antes.get(cid), dict) else {}
        estado_campanas[cid] = {"titulo": c.get("titulo"), "url": c.get("url"), "fuente": c.get("fuente"),
                                "juego": c.get("juego"), "tarifa": c.get("tarifa"), "usado": c.get("usado"),
                                "total": c.get("total"), "primer_visto": antes.get("primer_visto") or dia.isoformat(),
                                "ultimo_visto": dia.isoformat()}

    # Tema de cada campaña que podría entrar al Top 5 o al aviso: una sola llamada a Gemini (juego, canción u otro).
    # Sin cupo: GTA y las palabras de juego deciden, y lo demás queda fuera.
    ids_nuevas = {c["id"] for c in nuevas}
    por_clasificar = [c for c in campanas.values() if not motivo_fuera(c)
                      and (valor(c) is not None or c["id"] in ids_nuevas)]
    nota_temas = ""
    if por_clasificar and not gemini_pausa:
        nota_temas = clasificar_temas(por_clasificar, modo, clave, abrir_gemini, reloj)
    elif por_clasificar:
        nota_temas = "temas sin clasificar: sin lectura hoy (Gemini en pausa por cuota)"
    # Al Top 5 y al aviso sólo van campañas de juegos que no chocan con la marca. Lo que sólo vio el modelo (sin un id
    # de campaña en la página, como Clipeamos) entra al Top 5 marcado «sin verificar», pero nunca al aviso.
    apta = lambda c: not motivo_fuera(c) and not c.get("solo_modelo") and es_juego(c, palabras_juego)  # noqa: E731
    apta_top = lambda c: not motivo_fuera(c) and es_juego(c, palabras_juego)  # noqa: E731
    candidatas = [c for c in campanas.values() if valor(c) is not None and apta_top(c)]
    top = sorted(candidatas, key=lambda c: (-valor(c), not es_gta(c)))[:5]
    tarifa_min, queda_min = float(modo.cfg.get("tarifa_min_aviso", 1.0)), float(modo.cfg.get("queda_min_aviso", 500))
    encajan = [c for c in nuevas if apta(c)
               and (es_gta(c) or ((c.get("tarifa") or 0) >= tarifa_min and (queda(c) or 0) >= queda_min))]

    fichas = streamers_t(raiz)
    vistos_st = previo.get("streamers") if isinstance(previo.get("streamers"), dict) else {}
    st_nuevos = [] if not vistos_st else [f for f in fichas if f["twitch_login"] not in vistos_st]
    estado_streamers = {**{k: v for k, v in vistos_st.items()
                           if isinstance(v, str) and v >= (dia - timedelta(days=DIAS_OLVIDO)).isoformat()},
                        **{f["twitch_login"]: dia.isoformat() for f in fichas}}
    retiros = retiros_recientes(raiz, dia)

    relevantes = sorted([c for c in nuevas if apta(c)], key=lambda c: (not es_gta(c), -(valor(c) or 0)))
    fuera = [c for c in nuevas if motivo_fuera(c)]
    solo_modelo = [c for c in nuevas if c.get("solo_modelo") and not motivo_fuera(c)]
    otros_temas = [c for c in nuevas if not apta(c) and not motivo_fuera(c) and not c.get("solo_modelo")]
    n_gta = sum(1 for c in nuevas if es_gta(c))
    resumen = (f"{len(nuevas)} campañas nuevas ({n_gta} GTA 6; {len(relevantes)} de juegos sin choque con la marca), "
               f"{len(cerradas)} cerradas, {len(st_nuevos)} streamers nuevos, 0 vetos nuevos"
               + (" (línea base: primera corrida)" if linea_base else ""))
    lineas = [f"## Radar del {dia.isoformat()} (sin Claude)", "",
              "- Fuentes: " + "; ".join(fuentes_txt) + ".",
              "- Nuevas de juegos que no chocan con la marca: "
              + ("; ".join(linea_campana(c) for c in relevantes[:10]) or "ninguna")
              + (f" (y {len(relevantes) - 10} más)" if len(relevantes) > 10 else "") + ".",
              f"- Otras nuevas: {len(fuera)} que chocan con la marca (título, idioma, plataforma o descarte a mano)"
              + (f" ({', '.join(sorted({str(motivo_fuera(c)) for c in fuera}))})" if fuera else "")
              + f", {len(otros_temas)} de otros temas o sin clasificar"
              + (f", {len(solo_modelo)} que sólo vio Gemini (sin confirmar)" if solo_modelo else "")
              + (f". {nota_temas[:1].upper()}{nota_temas[1:]}" if nota_temas else "") + ".",
              "- Probables cierres (2 días sin aparecer): " + ("; ".join(f"[{d.get('titulo') or '?'}]({d.get('url') or ''})"
                                                                         for d in cerradas) or "ninguno") + ".",
              "- Streamers nuevos del buscador T (1,000 a 300,000 seguidores, español): "
              + ("; ".join(f"{f['twitch_login']} ({f.get('seguidores', '?')} seguidores, {f.get('juego', '?')})"
                           for f in st_nuevos[:10]) or ("línea base" if not vistos_st else "ninguno")) + ".",
              "- Reclamos de derechos: sin búsqueda web (Gemini gratis ya no busca en Google); retiros propios de los "
              "últimos 7 días: " + ("; ".join(retiros) or "ninguno") + ". `config/vetados.yml` sin cambios.",
              f"- Resumen: {resumen}."]

    aviso = ""
    aviso_pendiente = None
    if encajan:
        ya_aviso = previo.get("ultimo_aviso") == dia.isoformat()
        try:
            hoy_issues = [i for i in GitHub(repo_de(entorno), ejecutor).issues_abiertos("radar")
                          if _dia_gt(i.get("created_at")) == dia]
        except (subprocess.SubprocessError, OSError, ValueError):
            hoy_issues = []
        mejores = sorted(encajan, key=lambda c: (not es_gta(c), -(valor(c) or 0)))[:3]
        if linea_base:
            aviso = ("primera corrida: no se avisa (línea base); habría avisado de: "
                     + "; ".join(linea_campana(c) for c in mejores))
        elif ya_aviso or hoy_issues:
            aviso = "ya hubo aviso hoy"
        else:
            cuerpo = "\n".join(["Campañas nuevas que encajan (radar sin Claude). Lee el brief antes de unirte:", ""]
                               + [f"- {linea_campana(c)} — responde en el Project: «Sí: unirme a {c.get('titulo')}»"
                                  for c in mejores]
                               + ["", "No me uno ni creo cuentas: eso lo haces tú. Detalle en fuentes-candidatas.md."])
            titulo = f"Radar {dia.isoformat()}: {mejores[0].get('titulo') or 'campaña nueva'}" \
                     + (f" y {len(mejores) - 1} más" if len(mejores) > 1 else "")
            # Un título de una página ajena con «@alguien» no debe notificar a nadie.
            aviso_pendiente = (sin_menciones(titulo)[:120], sin_menciones(cuerpo))
            aviso = f"sí, issue `radar` de hoy con {len(mejores)} campaña(s)"
            previo["ultimo_aviso"] = dia.isoformat()
        lineas.append(f"- Aviso a Kevin: {aviso}.")
    else:
        lineas.append("- Aviso a Kevin: no (ninguna campaña nueva que encaje).")

    estado = {"fecha": dia.isoformat(), "resumen": resumen, "campanas": estado_campanas, "streamers": estado_streamers,
              "ultimo_aviso": previo.get("ultimo_aviso")}
    resultado = ef.guardar_seguro([
        # Sin ninguna fuente leída, el Top 5 de ayer se queda como está (no se pisa con una tabla vacía).
        Cambio(RUTA_CANDIDATAS, aplicar_candidatas(seccion_top(dia, top, fuentes_txt) if leidas_ok else None,
                                                   "\n".join(lineas) + "\n", dia), "Top 5 y sección del día"),
        Cambio(RUTA_ESTADO, aplicar_estado(estado), "campañas y streamers vistos"),
    ], f"Radar {dia}: {resumen} (sin Claude)")
    if aviso_pendiente and (not ef.activo or resultado in ("guardado", "nada que guardar")):
        # El aviso va después de guardar `ultimo_aviso`: si guardar falla, la próxima corrida lo intenta de nuevo y
        # nunca hay dos avisos el mismo día.
        try:
            hecho = ef.abrir_issue(repo_de(entorno), aviso_pendiente[0], aviso_pendiente[1], "radar")
            aviso = f"issue abierto: {hecho}" if hecho else "abriría el issue de aviso (ensayo)"
        except (subprocess.SubprocessError, OSError) as e:
            # `ultimo_aviso` ya quedó guardado: sin esto el aviso se perdería sin que nadie lo vea. En rojo, GitHub le
            # avisa a Kevin por correo, y el aviso queda entero en el log.
            aviso = f"no se pudo abrir el issue de aviso ({type(e).__name__})"
            ef.grave = aviso
            salida(f"::error::{aviso}: {aviso_pendiente[0]}")
            for linea in aviso_pendiente[1].splitlines():
                salida("  " + linea)
    salida(f"Radar {dia}: {resumen} · {resultado}" + (f" · aviso: {aviso}" if aviso_pendiente else ""))
    ef.resumen(f"Radar {dia}", fuentes_txt + [resumen, f"aviso: {aviso or 'no'}", resultado])
    return 1 if ef.grave else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
