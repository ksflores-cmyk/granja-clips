"""Vigilante sin modelo: reemplaza la tarea de Claude «Clips · Vigilante cada 3 h» (Kevin, «Migra y apaga»).

Corre al terminar cada corrida de la fábrica (y con un cron de respaldo). Sin LLM:
1. Lee las corridas de `fabrica.yml`, los issues abiertos con `alerta-roja`, `PAUSA`, el marcador y el registro.
2. Si en horario de publicación (09:00-22:00 GT) van más de 3 h sin una toma publicada o programada, mira el log de la
   última corrida (trabajo, descartes, errores) y relanza la fábrica UNA vez: nunca con PAUSA, nunca con otra corrida en
   curso y nunca dos veces en menos de ~3 h (sus relanzadas son las de `github-actions[bot]`).
3. Corridas seguidas en rojo = fallo de código: se anota, no se parchea. Nunca toca PAUSA ni publica nada.
Lo que pasa (relanzadas y problemas, sin repetir el mismo en el día) queda en `estado/vigilante.json`; el cierre diario
lo resume. Las alertas rojas ya llegan a Kevin como issue `alerta-roja` (los abre la fábrica).

Uso: python -m fabrica.sin_claude.vigilante
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time as reloj
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..config import raiz_repo
from ..pausa import esta_pausada
from . import interruptor
from .efectos import Cambio, Efectos, leer
from .github import GitHub, repo as repo_de
from .marcador import filas as filas_marcador, momento

RUTA_ESTADO = "estado/vigilante.json"
MAX_ENTRADAS = 120
BOT = "github-actions[bot]"
EN_CURSO = ("queued", "in_progress", "waiting", "requested", "pending")
EN_ROJO = ("failure", "timed_out", "startup_failure")
HORAS_SIN_DISPARO = 2
RE_SELLO = re.compile(r"^﻿?\d{4}-\d{2}-\d{2}T[\d:.]+Z\s?")
RE_CICLO = re.compile(r"^- (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) GT · ciclo: (.*)$")


def _t(texto) -> datetime | None:
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None


def _hm(t: datetime | None) -> str:
    if t is None:
        return "sin dato"
    t = interruptor.ahora_gt(t)
    return t.strftime("%d %b %H:%M") + " GT"


@dataclass
class Situacion:
    ahora: datetime
    ultima_toma: datetime | None
    tomas_hoy: int
    pausada: bool
    motivo_pausa: str
    corridas: list[dict] = field(default_factory=list)
    alertas: list[dict] = field(default_factory=list)
    ciclos_hoy: list[str] = field(default_factory=list)
    relanzadas_anotadas: list[datetime] = field(default_factory=list)


@dataclass
class Decision:
    estado: str             # ok | fuera de horario | relanzar | pausada | en curso | ya relanzada
    relanzar: bool
    detalle: str
    problemas: list[tuple[str, str]] = field(default_factory=list)     # (clave del día, texto)


def _es_relanzada(c: dict) -> bool:
    """Un workflow_dispatch que no es el de cron-job.org (que dispara en el minuto 0 de cada hora; con hasta 5 min de
    retraso): el del vigilante (github-actions[bot]) o uno a mano."""
    if c.get("event") != "workflow_dispatch":
        return False
    if (c.get("triggering_actor") or {}).get("login") == BOT:
        return True
    t = _t(c.get("created_at"))
    return bool(t) and t.minute > 5


def ultima_relanzada(corridas: list[dict], anotadas: list[datetime] | None = None) -> datetime | None:
    """La relanzada más reciente, por dos caminos independientes (para que nunca haya un bucle de relanzadas): las
    corridas de la fábrica que no lanzó cron-job.org y las relanzadas anotadas en estado/vigilante.json."""
    fechas = [_t(c.get("created_at")) for c in corridas if _es_relanzada(c)] + list(anotadas or [])
    fechas = [f for f in fechas if f]
    return max(fechas) if fechas else None


def decidir(s: Situacion, cfg: dict) -> Decision:
    problemas: list[tuple[str, str]] = []
    dia = s.ahora.date().isoformat()
    for a in s.alertas:
        problemas.append((f"alerta-{a.get('number')}", f"alerta roja abierta: #{a.get('number')} {a.get('title', '')}"))
    rojas = 0
    for c in s.corridas:                                  # la API las da de la más nueva a la más vieja
        if c.get("status") != "completed" or c.get("conclusion") in ("cancelled", "skipped"):
            continue
        if c.get("conclusion") in EN_ROJO:
            rojas += 1
        else:
            break
    if rojas >= int(cfg.get("corridas_en_rojo", 2)):
        problemas.append((f"rojas-{dia}", f"{rojas} corridas seguidas de la fábrica en rojo: fallo de código o de la "
                                          "corrida (se anota, no se parchea aquí)"))
    creadas = [t for t in (_t(c.get("created_at")) for c in s.corridas) if t]
    if not creadas or s.ahora - max(creadas) > timedelta(hours=HORAS_SIN_DISPARO):
        problemas.append((f"sin-disparo-{dia}", "la fábrica no corre desde "
                          + (_hm(max(creadas)) if creadas else "hace mucho") + " (¿cron-job.org dejó de dispararla?)"))
    en_curso = any(c.get("status") in EN_CURSO for c in s.corridas)

    desde = interruptor.hora_de(cfg.get("desde"), "09:00")
    hasta = interruptor.hora_de(cfg.get("hasta"), "22:00")
    if not (desde <= s.ahora.time() < hasta):
        return Decision("fuera de horario", False, f"fuera del horario de publicación "
                        f"({desde:%H:%M}-{hasta:%H:%M} GT); última toma {_hm(s.ultima_toma)}", problemas)
    if s.ultima_toma and s.ultima_toma > s.ahora:
        return Decision("ok", False, f"toma programada para {_hm(s.ultima_toma)}", problemas)
    inicio = s.ahora.replace(hour=desde.hour, minute=desde.minute, second=0, microsecond=0)
    referencia = max(s.ultima_toma, inicio) if s.ultima_toma else inicio
    horas = (s.ahora - referencia).total_seconds() / 3600
    if horas <= float(cfg.get("horas_sin_toma", 3)):
        return Decision("ok", False, f"última toma {_hm(s.ultima_toma)}; {horas:.1f} h sin toma en horario", problemas)
    base = f"{horas:.1f} h sin toma en horario (última: {_hm(s.ultima_toma)}; tomas de hoy: {s.tomas_hoy})"
    if s.pausada:
        problemas.append((f"pausa-{dia}", f"PAUSA: {s.motivo_pausa or 'sin motivo'}"))
        return Decision("pausada", False, base + f"; hay PAUSA ({s.motivo_pausa or 'sin motivo'}): no se relanza "
                        "y PAUSA no se toca", problemas)
    if en_curso:
        return Decision("en curso", False, base + "; hay una corrida de la fábrica en curso: no se lanza otra", problemas)
    previa = ultima_relanzada(s.corridas, s.relanzadas_anotadas)
    if previa and s.ahora - previa < timedelta(minutes=int(cfg.get("minutos_entre_relanzadas", 170))):
        return Decision("ya relanzada", False, base + f"; ya la relancé a las {_hm(previa)}", problemas)
    return Decision("relanzar", True, base, problemas)


# ---------------------------------------------------------------- diagnóstico del log (sin modelo)

def _motivo(texto: str) -> str:
    t = re.sub(r"\(.*?\)", "", texto)
    t = re.sub(r"\d+(?:[.,]\d+)?", "N", t)
    return " ".join(t.split())[:90]


def resumir_log(texto: str) -> dict:
    trabajo, motivo_no, previa = None, "", ""
    descartes: Counter = Counter()
    errores, resultados = [], []
    for cruda in (texto or "").splitlines():
        s = RE_SELLO.sub("", cruda).strip()
        if not s or s.startswith("[36;1m") or s.startswith("\x1b"):
            continue
        if s.startswith("trabajo="):
            trabajo = s.split("=", 1)[1].strip()
            if trabajo == "no":
                motivo_no = previa
        m = re.search(r"descartad[oa]\b.*?:\s+(.+)$", s)
        if m and not s.startswith("buscador T"):
            descartes[_motivo(m.group(1))] += 1
        if s.startswith("Traceback") or s.startswith("##[error]") or re.match(r"^\w*(Error|Exception)\b", s):
            errores.append(s[:200])
        if re.search(r": (programada|subido directo)\b|\bsin toma\b|sin tiempo", s):
            resultados.append(s[:160])
        if not s.startswith("##["):
            previa = s[:200]
    return {"trabajo": trabajo, "motivo_no": motivo_no, "descartes": descartes.most_common(3),
            "errores": errores[-2:], "resultados": resultados[-3:]}


def texto_diagnostico(corrida: dict | None, r: dict) -> str:
    if not corrida:
        return "sin corrida que mirar"
    partes = [f"corrida {corrida.get('id')} ({corrida.get('conclusion') or corrida.get('status')}, "
              f"{_hm(_t(corrida.get('created_at')))})"]
    if r.get("trabajo") == "no":
        partes.append("decidir: sin trabajo" + (f" ({r['motivo_no']})" if r.get("motivo_no") else ""))
    if r.get("descartes"):
        partes.append("descartes: " + ", ".join(f"{m} ×{n}" for m, n in r["descartes"]))
    if r.get("resultados"):
        partes.append("resultado: " + r["resultados"][-1])
    if r.get("errores"):
        partes.append("error: " + r["errores"][-1])
    return "; ".join(partes)


# ---------------------------------------------------------------- situación desde el repo

def situacion(raiz, ahora: datetime, gh: GitHub) -> Situacion:
    raiz = raiz_repo(raiz)
    lista = filas_marcador(leer(raiz / "marcador.csv"))
    momentos = [m for m in (momento(f) for f in lista) if m]
    hoy = ahora.date()
    tomas_hoy = len({f.get("toma") for f in lista if (momento(f) and momento(f).date() == hoy)})
    pausada, motivo = esta_pausada(raiz)
    ciclos = []
    for linea in (leer(raiz / "registro.md") or "").splitlines():
        m = RE_CICLO.match(linea.strip())
        if m and m.group(1) == hoy.isoformat():
            ciclos.append(m.group(3))
    try:
        anotadas = json.loads(leer(raiz / RUTA_ESTADO) or "{}").get("entradas") or []
    except (ValueError, AttributeError):
        anotadas = []
    relanzadas = [_t(e.get("cuando")) for e in anotadas if isinstance(e, dict) and e.get("estado") == "relanzada"]
    return Situacion(ahora=ahora, ultima_toma=max(momentos) if momentos else None, tomas_hoy=tomas_hoy,
                     pausada=pausada, motivo_pausa=motivo, corridas=gh.corridas("fabrica.yml", 30),
                     alertas=gh.issues_abiertos("alerta-roja"), ciclos_hoy=ciclos,
                     relanzadas_anotadas=[r for r in relanzadas if r])


def _aplicar_entradas(nuevas: list[dict]):
    def aplicar(texto: str | None) -> str | None:
        try:
            datos = json.loads(texto) if texto else {}
        except ValueError:
            datos = {}
        if not isinstance(datos, dict):
            datos = {}
        entradas = [e for e in datos.get("entradas") or [] if isinstance(e, dict)]
        claves = {e.get("clave") for e in entradas if e.get("clave")}
        agregar = [e for e in nuevas if not e.get("clave") or e["clave"] not in claves]
        if not agregar:
            return None
        datos["entradas"] = (entradas + agregar)[-MAX_ENTRADAS:]
        return json.dumps(datos, indent=1, ensure_ascii=False) + "\n"
    return aplicar


def sigue_haciendo_falta(gh) -> str | None:
    """Justo antes de relanzar vuelve a mirar, porque leer el log tarda: si arrancó una corrida o apareció PAUSA en ese
    rato, no se relanza. Si no se puede mirar, tampoco (la corrida siguiente lo intenta)."""
    try:
        if any(c.get("status") in EN_CURSO for c in gh.corridas("fabrica.yml", 5)):
            return "una corrida de la fábrica arrancó mientras revisaba"
        if gh.hay_pausa_en_main():
            return "apareció PAUSA en main mientras revisaba"
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        return f"no se pudo volver a mirar GitHub ({type(e).__name__})"
    return None


def main(argv=None, raiz=None, entorno=None, ejecutor=subprocess.run, ahora: datetime | None = None,
         salida=print, dormir=reloj.sleep) -> int:
    raiz = raiz_repo(raiz)
    modo = interruptor.modo("vigilante", raiz, entorno)
    t = interruptor.ahora_gt(ahora)
    nombre = repo_de(entorno)
    gh = GitHub(nombre, ejecutor)
    ef = Efectos(modo, raiz, ejecutor, salida, entorno)
    salida(f"Vigilante {t:%Y-%m-%d %H:%M} GT · modo {modo.etiqueta} ({modo.motivo})")
    try:
        s = situacion(raiz, t, gh)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as e:
        salida(f"Vigilante {t:%H:%M}: problema: no se pudo leer GitHub ({type(e).__name__})")
        ef.resumen("Vigilante", [f"no se pudo leer GitHub ({type(e).__name__})"])
        return 0
    d = decidir(s, modo.cfg)
    lineas = [f"estado: {d.estado}", d.detalle]
    if s.ciclos_hoy:
        lineas.append(f"ciclos de hoy: {len(s.ciclos_hoy)} ({sum('programada' in c for c in s.ciclos_hoy)} con toma)")
    diagnostico = ""
    if d.estado not in ("ok", "fuera de horario") or any(k.startswith("rojas") for k, _ in d.problemas):
        terminadas = [c for c in s.corridas if c.get("status") == "completed"]
        try:
            log = gh.log_de_corrida(terminadas[0]["id"]) if terminadas else ""
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            log = ""
        diagnostico = texto_diagnostico(terminadas[0] if terminadas else None, resumir_log(log))
        lineas.append("diagnóstico: " + diagnostico)
    lineas += [texto for _, texto in d.problemas]

    relanzada = None
    fallo_relanzar = ""
    ya_no = sigue_haciendo_falta(gh) if d.relanzar else None
    if ya_no:
        lineas.append(f"no se relanza: {ya_no}")
        salida(f"no se relanza: {ya_no}")
    if d.relanzar and not ya_no:
        antes = t
        try:
            lanzada = ef.relanzar_fabrica(nombre)
        except (subprocess.SubprocessError, OSError) as e:
            lanzada = False
            fallo_relanzar = f"no se pudo relanzar la fábrica ({type(e).__name__})"
            salida(f"::warning::{fallo_relanzar}")
        if lanzada:
            relanzada = "sin id"
            for _ in range(4):                        # el id tarda unos segundos en aparecer
                dormir(5)
                try:
                    nuevas = [c for c in gh.corridas("fabrica.yml", 5)
                              if (c.get("triggering_actor") or {}).get("login") == BOT
                              and (_t(c.get("created_at")) or antes) >= antes - timedelta(minutes=2)]
                except (subprocess.SubprocessError, OSError, ValueError):
                    nuevas = []
                if nuevas:
                    relanzada = nuevas[0].get("id")
                    break

    entradas = []
    cuando = t.replace(microsecond=0).isoformat()
    if d.estado == "relanzar":
        entradas.append({"cuando": cuando, "estado": "relanzada" if relanzada else ("problema" if fallo_relanzar
                                                                                   else "relanzaría"),
                         "detalle": d.detalle + (f"; {fallo_relanzar}" if fallo_relanzar else "")
                         + (f"; {diagnostico}" if diagnostico else ""), "corrida": relanzada})
    for clave, texto in d.problemas:
        entradas.append({"cuando": cuando, "estado": "problema", "detalle": texto
                         + (f"; {diagnostico}" if diagnostico and clave.startswith("rojas") else ""), "clave": clave})
    resultado = ef.guardar_seguro([Cambio(RUTA_ESTADO, _aplicar_entradas(entradas), "relanzadas y problemas del día")],
                                  f"vigilante {t:%Y-%m-%d %H:%M}") if entradas else "nada que anotar"
    lineas.append(f"estado/vigilante.json: {resultado}")

    if d.estado == "relanzar":
        final = (f"relanzada {relanzada}" if relanzada else
                 f"problema: {fallo_relanzar}" if fallo_relanzar else "relanzaría la fábrica (ensayo)")
    elif d.estado in ("ok", "fuera de horario") and not d.problemas:
        final = "ok"
    else:
        final = "problema: " + (d.detalle if d.estado not in ("ok", "fuera de horario") else d.problemas[0][1])
    salida(f"Vigilante {t:%H:%M}: {final}")
    for l in lineas:
        salida("  " + l)
    ef.resumen("Vigilante", lineas)
    return 1 if ef.grave else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
