"""Interruptor de la Granja sin Claude: decide, por flujo, si corre de verdad o en ensayo.

Un flujo es `activo` sólo si TODO esto se cumple; cualquier otra cosa es ensayo (falla cerrada):
- `config/granja-sin-claude.yml` se puede leer y tiene `activo: true` (booleano, no «true» entre comillas);
- el bloque del flujo tiene `activo: true`;
- nadie pidió ensayo (`GRANJA_ENSAYO` vacío: los workflows lo ponen en las PR y en el ensayo a mano);
- dentro de Actions, la corrida es de `main` (en una PR o en otra rama siempre es ensayo).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import yaml

from ..config import raiz_repo

ZONA = ZoneInfo("America/Guatemala")
RUTA = "config/granja-sin-claude.yml"
FLUJOS = ("vigilante", "cierre", "radar")
EVENTOS_AUTOMATICOS = ("workflow_run", "schedule")

POR_DEFECTO = {
    "vigilante": {"activo": False, "desde": "09:00", "hasta": "22:00", "horas_sin_toma": 3,
                  "minutos_entre_relanzadas": 170, "corridas_en_rojo": 2},
    "cierre": {"activo": False, "hora": "23:00", "ventana_horas": 96, "max_llamadas_buffer": 6, "presupuesto_s": 420},
    "radar": {"activo": False, "hora": "10:00", "fuentes": [], "tarifa_min_aviso": 1.0, "queda_min_aviso": 500,
              "excluir_palabras": [], "presupuesto_s": 480},
    "gemini": {"modelos": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3-flash-preview"],
               "tiempo_s": 60},
}


@dataclass
class Modo:
    flujo: str
    activo: bool
    motivo: str                      # por qué es ensayo (o «activo»)
    cfg: dict = field(default_factory=dict)       # bloque del flujo con sus valores por defecto
    gemini: dict = field(default_factory=dict)

    @property
    def etiqueta(self) -> str:
        return "activo" if self.activo else "ensayo"


def cargar(raiz=None) -> tuple[dict, str]:
    """(config, error). Si no se puede leer, ({}, motivo): el llamador lo trata como ensayo."""
    ruta = raiz_repo(raiz) / RUTA
    try:
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, f"falta {RUTA}"
    except (OSError, yaml.YAMLError) as e:
        return {}, f"{RUTA} ilegible ({type(e).__name__})"
    if not isinstance(datos, dict):
        return {}, f"{RUTA} no es un diccionario"
    return datos, ""


def _bloque(datos: dict, nombre: str) -> dict:
    propio = datos.get(nombre)
    return {**POR_DEFECTO[nombre], **(propio if isinstance(propio, dict) else {})}


def modo(flujo: str, raiz=None, entorno=None) -> Modo:
    if flujo not in FLUJOS:
        raise ValueError(f"flujo desconocido: {flujo}")
    entorno = os.environ if entorno is None else entorno
    datos, error = cargar(raiz)
    bloque = _bloque(datos, flujo)
    razones = []
    if error:
        razones.append(error)
    if datos.get("activo") is not True:
        razones.append("interruptor general en false")
    if bloque.get("activo") is not True:
        razones.append(f"{flujo}.activo en false")
    if str(entorno.get("GRANJA_ENSAYO", "")).strip().lower() not in ("", "0", "false", "no"):
        razones.append("ensayo pedido")
    if entorno.get("GITHUB_ACTIONS") == "true" and entorno.get("GITHUB_REF") != "refs/heads/main":
        razones.append(f"fuera de main ({entorno.get('GITHUB_REF') or 'sin ref'})")
    return Modo(flujo, not razones, "; ".join(razones) or "activo", bloque, _bloque(datos, "gemini"))


# ---------------------------------------------------------------- reloj

def ahora_gt(ahora: datetime | None = None) -> datetime:
    """La hora de Guatemala (con zona). `ahora` sin zona se toma como UTC."""
    if ahora is None:
        return datetime.now(ZONA)
    if ahora.tzinfo is None:
        from datetime import timezone
        ahora = ahora.replace(tzinfo=timezone.utc)
    return ahora.astimezone(ZONA)


def hora_de(texto: str, defecto: str = "00:00") -> time:
    try:
        hh, mm = (int(x) for x in str(texto).split(":"))
        return time(hh, mm)
    except (TypeError, ValueError):
        hh, mm = (int(x) for x in defecto.split(":"))
        return time(hh, mm)


def en_hora_de_ensayo(ahora: datetime, hora: str) -> bool:
    """En ensayo, los disparos automáticos (fin de la fábrica, cron) sólo corren en la hora del flujo: así el ensayo
    pasa una vez al día, a la misma hora que la tarea de Claude que reemplaza, sin gastar cuota de Buffer ni de Gemini."""
    h = hora_de(hora)
    inicio = ahora.replace(hour=h.hour, minute=h.minute, second=0, microsecond=0)
    return inicio <= ahora < inicio + timedelta(hours=1)


def evento(entorno=None) -> str:
    entorno = os.environ if entorno is None else entorno
    return str(entorno.get("GITHUB_EVENT_NAME") or "manual")
