"""La única puerta de salida de los flujos sin Claude: escribir, guardar en main, relanzar la fábrica, abrir un issue.

En ensayo (`modo.activo` falso) ningún método llama a `git`, a `gh` ni escribe un archivo: sólo anota lo que haría y,
para cada archivo, el diff exacto. En activo:
- `guardar` parte SIEMPRE de origin/main recién bajado, aplica los cambios (funciones puras texto -> texto) y hace
  commit y push con 3 intentos; si otro push llegó antes, vuelve a bajar main y re-aplica. Sólo corre dentro de Actions
  (en una copia local sería pisar trabajo sin guardar).
- `relanzar_fabrica` y `abrir_issue` usan `gh` con el GITHUB_TOKEN del workflow.
"""
from __future__ import annotations

import difflib
import os
import random
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..config import raiz_repo
from .interruptor import Modo

LINEAS_DIFF = 80
AUTOR = ("granja-sin-claude", "granja-sin-claude@users.noreply.github.com")
INTENTOS = 5                     # los 3 flujos y la fábrica empujan a main: entre intentos, espera con azar
# Push rechazado por permisos o por una regla de la rama (GH006, GH013): reintentar no lo arregla.
RE_SIN_PERMISO = re.compile(r"GH006|GH013|protected branch|permission|denied|\b403\b|not allowed|write access", re.I)


class ErrorGuardado(Exception):
    """No se pudo guardar en main (fuera de Actions, o push rechazado INTENTOS veces)."""


class ErrorPermiso(ErrorGuardado):
    """El push a main no tiene permiso (rama protegida, token sin escritura): no es pasajero."""


@dataclass
class Cambio:
    ruta: str                                         # relativa a la raíz del repo
    aplicar: Callable[[str | None], str | None]       # texto actual (None si no existe) -> nuevo (None: sin cambio)
    motivo: str = ""


def leer(ruta: Path) -> str | None:
    """Texto tal cual (sin traducir fines de línea), o None si no existe."""
    try:
        with open(ruta, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def escribir(ruta: Path, texto: str) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", encoding="utf-8", newline="") as f:
        f.write(texto)


class Efectos:
    def __init__(self, modo: Modo, raiz=None, ejecutor=subprocess.run, salida=print, entorno=None, dormir=time.sleep):
        self.modo = modo
        self.dormir = dormir
        self.activo = bool(modo.activo)
        self.raiz = raiz_repo(raiz)
        self.ejecutor = ejecutor
        self.salida = salida
        self.entorno = os.environ if entorno is None else entorno
        self.plan: list[str] = []        # ensayo: lo que haría
        self.hecho: list[str] = []       # activo: lo que hizo
        self.grave: str | None = None    # un fallo que no se arregla solo: el flujo termina en rojo

    # ---------------------------------------------------------------- anotar

    def _plan(self, texto: str, detalle: list[str] | None = None) -> None:
        self.plan.append(texto)
        self.salida(f"[ensayo] {texto}")
        for linea in detalle or []:
            self.plan.append("    " + linea)
            self.salida("    " + linea)

    def _hecho(self, texto: str) -> None:
        self.hecho.append(texto)
        self.salida(texto)

    # ---------------------------------------------------------------- fábrica e issues

    def relanzar_fabrica(self, repo: str) -> bool:
        if not self.activo:
            self._plan("relanzaría la fábrica una vez: gh workflow run fabrica.yml --ref main")
            return False
        self.ejecutor(["gh", "workflow", "run", "fabrica.yml", "-R", repo, "--ref", "main"],
                      check=True, capture_output=True, text=True, timeout=60)
        self._hecho("relancé la fábrica (gh workflow run fabrica.yml --ref main)")
        return True

    def abrir_issue(self, repo: str, titulo: str, cuerpo: str, etiqueta: str, color: str = "0E8A16") -> str | None:
        if not self.activo:
            self._plan(f"abriría el issue «{titulo}» con la etiqueta `{etiqueta}`", cuerpo.splitlines()[:15])
            return None
        # La etiqueta puede existir ya: sin `check`.
        self.ejecutor(["gh", "label", "create", etiqueta, "--color", color, "--force", "-R", repo],
                      capture_output=True, text=True, timeout=60)
        r = self.ejecutor(["gh", "issue", "create", "-R", repo, "--title", titulo, "--label", etiqueta,
                           "--body", cuerpo], check=True, capture_output=True, text=True, timeout=60)
        url = (getattr(r, "stdout", "") or "").strip()
        self._hecho(f"abrí el issue {url or titulo}")
        return url or titulo

    # ---------------------------------------------------------------- archivos

    def guardar(self, cambios: list[Cambio], mensaje: str, antes_de_subir=None) -> str:
        """`antes_de_subir()` (opcional) se mira justo antes de cada push: si devuelve un motivo, no se sube nada."""
        if not self.activo:
            return self._ensayo(cambios)
        return self._en_main(cambios, mensaje, antes_de_subir)

    def _ensayo(self, cambios: list[Cambio]) -> str:
        n = 0
        for c in cambios:
            antes = leer(self.raiz / c.ruta)
            despues = c.aplicar(antes)
            if despues is None or despues == antes:
                continue
            n += 1
            diff = list(difflib.unified_diff((antes or "").splitlines(), despues.splitlines(),
                                             f"a/{c.ruta}", f"b/{c.ruta}", lineterm="", n=1))
            extra = [f"… y {len(diff) - LINEAS_DIFF} líneas más del diff"] if len(diff) > LINEAS_DIFF else []
            self._plan(f"escribiría {c.ruta}" + (f" ({c.motivo})" if c.motivo else ""),
                       [l[:400] for l in diff[:LINEAS_DIFF]] + extra)
        return f"ensayo: {n} archivo(s) que escribiría, nada escrito" if n else "ensayo: sin cambios que escribir"

    def _git(self, *args: str, check: bool = True):
        return self.ejecutor(["git", "-C", str(self.raiz), *args], check=check, capture_output=True, text=True,
                             timeout=120)

    def _en_main(self, cambios: list[Cambio], mensaje: str, antes_de_subir=None) -> str:
        if self.entorno.get("GITHUB_ACTIONS") != "true":
            raise ErrorGuardado("guardar en main sólo corre dentro de GitHub Actions")
        rutas = [c.ruta for c in cambios]
        for intento in range(INTENTOS):
            if intento:
                self.dormir(random.uniform(2, 6) * intento)
            self._git("fetch", "-q", "origin", "main")
            self._git("reset", "-q", "--hard", "origin/main")
            for c in cambios:
                ruta = self.raiz / c.ruta
                antes = leer(ruta)
                despues = c.aplicar(antes)
                if despues is not None and despues != antes:
                    escribir(ruta, despues)
            if not (self._git("status", "--porcelain", "--", *rutas).stdout or "").strip():
                self._hecho("nada que guardar")
                return "nada que guardar"
            self._git("add", "--", *rutas)
            self._git("-c", f"user.name={AUTOR[0]}", "-c", f"user.email={AUTOR[1]}", "commit", "-q", "-m",
                      f"[skip ci] {mensaje}")
            motivo = antes_de_subir() if antes_de_subir else None
            if motivo:
                self._git("reset", "-q", "--hard", "origin/main")
                self._hecho(f"no se subió: {motivo}")
                return f"pospuesto: {motivo}"
            push = self._git("push", "-q", "origin", "HEAD:main", check=False)
            if push.returncode == 0:
                self._hecho(f"guardé en main: {', '.join(rutas)}")
                return "guardado"
            if RE_SIN_PERMISO.search(push.stderr or ""):
                # No se arregla reintentando (rama protegida, token sin `contents: write`): que se vea en rojo.
                raise ErrorPermiso(f"el push a main no tiene permiso: {(push.stderr or '').strip()[:160]}")
        raise ErrorGuardado(f"el push a main fue rechazado {INTENTOS} veces")

    def guardar_seguro(self, cambios: list[Cambio], mensaje: str, antes_de_subir=None) -> str:
        """Como `guardar`, pero un fallo de git (push rechazado, red) no tumba el flujo: se avisa en el log y en el
        resumen, y la corrida termina en verde (la siguiente vuelve a intentarlo)."""
        try:
            return self.guardar(cambios, mensaje, antes_de_subir)
        except ErrorPermiso as e:
            texto = f"no se pudo guardar en main: {e}"
            self.salida(f"::error::{texto}")
            self.hecho.append(texto)
            self.grave = texto              # el flujo termina en rojo: GitHub le avisa a Kevin por correo
            return texto
        except (ErrorGuardado, subprocess.SubprocessError, OSError) as e:
            texto = f"no se pudo guardar en main ({type(e).__name__}: {str(e)[:160]}); se reintenta en la próxima corrida"
            self.salida(f"::warning::{texto}")
            self.hecho.append(texto)
            return texto

    # ---------------------------------------------------------------- resumen de la corrida

    def resumen(self, titulo: str, lineas: list[str]) -> None:
        """Escribe el resumen de la corrida en la página del job (GITHUB_STEP_SUMMARY), si existe."""
        ruta = self.entorno.get("GITHUB_STEP_SUMMARY")
        if not ruta:
            return
        cuerpo = [f"## {titulo}", "", f"Modo: **{self.modo.etiqueta}** ({self.modo.motivo})", ""]
        cuerpo += [f"- {l}" for l in lineas]
        if self.plan:
            cuerpo += ["", "### Lo que haría (ensayo)", "", "```diff", *self.plan, "```"]
        if self.hecho:
            cuerpo += ["", "### Lo que hizo", "", *[f"- {h}" for h in self.hecho]]
        with open(ruta, "a", encoding="utf-8") as f:
            f.write("\n".join(cuerpo) + "\n")
