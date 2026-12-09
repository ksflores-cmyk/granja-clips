"""Lecturas de GitHub con `gh api` (usa GH_TOKEN). Sólo lee: nada aquí cambia el repo, las corridas ni los issues."""
from __future__ import annotations

import json
import os
import subprocess

REPO_POR_DEFECTO = "ksflores-cmyk/granja-clips"
TOPE_LOG = 400_000          # caracteres finales del log que se miran


def repo(entorno=None) -> str:
    entorno = os.environ if entorno is None else entorno
    return entorno.get("GITHUB_REPOSITORY") or REPO_POR_DEFECTO


class GitHub:
    def __init__(self, nombre_repo: str, ejecutor=subprocess.run):
        self.repo = nombre_repo
        self.ejecutor = ejecutor

    def _gh(self, ruta: str) -> str:
        r = self.ejecutor(["gh", "api", ruta], check=True, capture_output=True, text=True, timeout=90)
        return r.stdout or ""

    def api(self, ruta: str):
        return json.loads(self._gh(ruta) or "null")

    def corridas(self, workflow: str = "fabrica.yml", n: int = 20) -> list[dict]:
        datos = self.api(f"repos/{self.repo}/actions/workflows/{workflow}/runs?per_page={n}") or {}
        return [c for c in datos.get("workflow_runs") or [] if isinstance(c, dict)]

    def hay_pausa_en_main(self) -> bool:
        """¿Existe PAUSA en main ahora mismo? (404 = no; cualquier otro error se propaga)."""
        try:
            datos = self.api(f"repos/{self.repo}/contents/PAUSA?ref=main")
        except subprocess.CalledProcessError as e:
            if "404" in str(e.stderr or "") or "Not Found" in str(e.stderr or ""):
                return False
            raise
        return isinstance(datos, dict) and bool(datos.get("sha"))

    def issues_abiertos(self, etiqueta: str) -> list[dict]:
        datos = self.api(f"repos/{self.repo}/issues?state=open&labels={etiqueta}&per_page=30") or []
        return [i for i in datos if isinstance(i, dict) and "pull_request" not in i]

    def log_de_corrida(self, run_id) -> str:
        """El log del primer job de la corrida (el de la fábrica tiene uno solo con trabajo), recortado al final."""
        jobs = (self.api(f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=10") or {}).get("jobs") or []
        jobs = [j for j in jobs if isinstance(j, dict)]
        principal = next((j for j in jobs if j.get("name") == "fabrica"), jobs[0] if jobs else None)
        if not principal:
            return ""
        return self._gh(f"repos/{self.repo}/actions/jobs/{principal['id']}/logs")[-TOPE_LOG:]
