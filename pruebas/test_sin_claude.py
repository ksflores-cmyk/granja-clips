"""Granja sin Claude (Kevin, «Migra y apaga»): Vigilante, Cierre diario y Radar en GitHub Actions.

La prueba que manda: con `activo: false` (como viene el interruptor) ningún flujo escribe un solo byte en el repo, ni
hace commit o push, ni relanza la fábrica, ni abre issues; sólo muestra lo que haría. Sin red: GitHub, Buffer, YouTube,
la web y Gemini van con transportes falsos.
"""
import hashlib
import io
import json
import shutil
import subprocess
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from fabrica.sin_claude import cierre, efectos, interruptor, radar, vigilante
from fabrica.sin_claude.efectos import Cambio, Efectos
from fabrica.sin_claude.interruptor import ZONA, Modo

RAIZ_REAL = Path(__file__).resolve().parent.parent
DATOS = Path(__file__).resolve().parent / "datos" / "sin_claude"
FLUJOS = RAIZ_REAL / ".github" / "workflows"
REPO = "ksflores-cmyk/granja-clips"
ARCHIVOS = ["marcador.csv", "registro.md", "aprendizajes.md", "fuentes-candidatas.md", "fuentes.yml", "retiros.md",
            "config/granja-sin-claude.yml", "config/canales.yml", "config/ojos.yml", "estado/fichas-t.yml",
            "estado/actions-minutos.json"]
ESCRITURAS = (("gh", "workflow"), ("gh", "issue"), ("gh", "label"), ("gh", "pr"))
GIT_ESCRITURA = {"commit", "push", "reset", "add", "rm", "checkout", "merge", "rebase", "fetch"}


# ---------------------------------------------------------------- utilidades

@pytest.fixture
def raiz(tmp_path):
    destino = tmp_path / "repo"
    for rel in ARCHIVOS:
        (destino / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RAIZ_REAL / rel, destino / rel)
    return destino


def huella(raiz: Path) -> dict:
    return {str(p.relative_to(raiz)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(raiz.rglob("*")) if p.is_file()}


def apagar(raiz: Path):
    """Config apagada, pase lo que pase con la real (que se enciende de a poco)."""
    cfg = yaml.safe_load((raiz / "config/granja-sin-claude.yml").read_text(encoding="utf-8"))
    cfg["activo"] = False
    for f in interruptor.FLUJOS:
        cfg[f]["activo"] = False
    (raiz / "config/granja-sin-claude.yml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")


def activar(raiz: Path, *flujos):
    cfg = yaml.safe_load((raiz / "config/granja-sin-claude.yml").read_text(encoding="utf-8"))
    cfg["activo"] = True
    for f in flujos:
        cfg[f]["activo"] = True
    (raiz / "config/granja-sin-claude.yml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")


class Ejecutor:
    """Falso `subprocess.run`: responde `gh api` por la ruta y anota toda llamada."""

    def __init__(self, api=None, textos=None, git_status=" M archivo\n"):
        self.api = api or {}
        self.textos = textos or {}
        self.git_status = git_status          # lo que responde `git status --porcelain` (vacío: nada que guardar)
        self.llamadas = []

    def __call__(self, cmd, check=False, capture_output=True, text=True, timeout=None):
        cmd = list(cmd)
        self.llamadas.append(cmd)
        salida = ""
        if cmd[:2] == ["gh", "api"]:
            ruta = cmd[2]
            for pref, valor in self.textos.items():
                if pref in ruta:
                    salida = valor
                    break
            else:
                for pref, valor in self.api.items():
                    if pref in ruta:
                        salida = json.dumps(valor)
                        break
                else:
                    salida = "[]" if "/issues" in ruta else "{}"
        if cmd[:3] == ["gh", "issue", "create"]:
            salida = f"https://github.com/{REPO}/issues/99\n"
        if cmd[:1] == ["git"] and "status" in cmd:
            salida = self.git_status
        return subprocess.CompletedProcess(cmd, 0, salida, "")

    def escrituras(self):
        malas = []
        for c in self.llamadas:
            if tuple(c[:2]) in ESCRITURAS:
                malas.append(c)
            if c and c[0] == "git" and GIT_ESCRITURA & set(c):
                malas.append(c)
        return malas


class EjecutorSinPush(Ejecutor):
    """Como `Ejecutor`, pero `git push` siempre es rechazado (por defecto, porque otro flujo subió antes)."""

    def __init__(self, *a, stderr=" ! [rejected] HEAD -> main (fetch first)", **k):
        super().__init__(*a, **k)
        self.stderr = stderr

    def __call__(self, cmd, check=False, capture_output=True, text=True, timeout=None):
        r = super().__call__(cmd, check, capture_output, text, timeout)
        if list(cmd)[:1] == ["git"] and "push" in cmd:
            return subprocess.CompletedProcess(list(cmd), 1, "", self.stderr)
        return r


class EjecutorSinIssue(Ejecutor):
    """Como `Ejecutor`, pero `gh issue create` falla (la API de GitHub no respondió)."""

    def __call__(self, cmd, check=False, capture_output=True, text=True, timeout=None):
        if list(cmd)[:3] == ["gh", "issue", "create"]:
            self.llamadas.append(list(cmd))
            raise subprocess.CalledProcessError(1, list(cmd), "", "HTTP 502")
        return super().__call__(cmd, check, capture_output, text, timeout)


class Respuesta(io.BytesIO):
    def __init__(self, cuerpo: bytes, status=200, headers=None):
        super().__init__(cuerpo)
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def gemini_ok(respuesta: dict):
    def abrir(req, timeout=None):
        texto = json.dumps(respuesta, ensure_ascii=False)
        return Respuesta(json.dumps({"candidates": [{"content": {"parts": [{"text": texto}]}}]}).encode())
    return abrir


def gemini_429(req, timeout=None):
    raise urllib.error.HTTPError(req.full_url, 429, "cuota", {}, None)


def corrida(i, minutos_atras, ahora, estado="completed", conclusion="success", actor="ksflores-cmyk",
            evento="workflow_dispatch", a_mano=False):
    t = (ahora - timedelta(minutes=minutos_atras)).astimezone(timezone.utc)
    if actor != "github-actions[bot]" and evento == "workflow_dispatch" and not a_mano:
        t = t.replace(minute=0, second=10)          # cron-job.org dispara en el minuto 0 de cada hora
    return {"id": i, "status": estado, "conclusion": conclusion if estado == "completed" else None,
            "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": evento, "triggering_actor": {"login": actor}}


def entorno(**extra):
    base = {"GITHUB_REPOSITORY": REPO}
    base.update(extra)
    return base


ENTORNO_MAIN = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/heads/main"}


# ---------------------------------------------------------------- interruptor

def test_la_config_real_solo_enciende_lo_autorizado():
    # Se enciende de a poco (Kevin, 9 dic): primero el vigilante; cierre y radar siguen en ensayo.
    cfg = yaml.safe_load((RAIZ_REAL / "config/granja-sin-claude.yml").read_text(encoding="utf-8"))
    # (9 dic, tarde: cierre y radar ya se encienden también; el vigilante corrió 2 veces real.)
    assert cfg["vigilante"]["activo"] is True
    # En una rama que no es main, ni el vigilante actúa.
    rama = {"GITHUB_ACTIONS": "true", "GITHUB_REF": "refs/pull/50/merge"}
    for f in interruptor.FLUJOS:
        assert interruptor.modo(f, RAIZ_REAL, rama).activo is False


@pytest.mark.parametrize("caso", ["sin_archivo", "roto", "texto_true", "general_false", "flujo_false", "ensayo_pedido",
                                  "fuera_de_main"])
def test_el_interruptor_falla_cerrado(raiz, caso):
    activar(raiz, "vigilante")
    env = dict(ENTORNO_MAIN)
    ruta = raiz / "config/granja-sin-claude.yml"
    if caso == "sin_archivo":
        ruta.unlink()
    elif caso == "roto":
        ruta.write_text("activo: [\n", encoding="utf-8")
    elif caso == "texto_true":
        ruta.write_text('activo: "true"\nvigilante: {activo: "true"}\n', encoding="utf-8")
    elif caso == "general_false":
        ruta.write_text("activo: false\nvigilante: {activo: true}\n", encoding="utf-8")
    elif caso == "flujo_false":
        ruta.write_text("activo: true\nvigilante: {activo: false}\n", encoding="utf-8")
    elif caso == "ensayo_pedido":
        env["GRANJA_ENSAYO"] = "1"
    elif caso == "fuera_de_main":
        env["GITHUB_REF"] = "refs/pull/50/merge"
    m = interruptor.modo("vigilante", raiz, env)
    assert m.activo is False and m.motivo != "activo"


def test_activo_sólo_con_los_dos_true_en_main(raiz):
    apagar(raiz)
    activar(raiz, "vigilante")
    assert interruptor.modo("vigilante", raiz, ENTORNO_MAIN).activo is True
    assert interruptor.modo("cierre", raiz, ENTORNO_MAIN).activo is False      # su bloque sigue en false
    assert interruptor.modo("vigilante", raiz, {}).activo is True              # fuera de Actions (local) sí cuenta


def test_hora_de_ensayo():
    t = datetime(2026, 12, 7, 23, 5, tzinfo=ZONA)
    assert interruptor.en_hora_de_ensayo(t, "23:00")
    assert not interruptor.en_hora_de_ensayo(t.replace(hour=22, minute=59), "23:00")
    assert not interruptor.en_hora_de_ensayo(t.replace(hour=10), "23:00")


# ---------------------------------------------------------------- efectos

def test_en_ensayo_efectos_no_llama_a_nada_ni_escribe(raiz):
    def explota(*a, **k):
        raise AssertionError("en ensayo no se ejecuta nada")
    ef = Efectos(Modo("vigilante", False, "prueba"), raiz, explota, salida=lambda *_: None)
    antes = huella(raiz)
    assert ef.relanzar_fabrica(REPO) is False
    assert ef.abrir_issue(REPO, "t", "cuerpo", "radar") is None
    r = ef.guardar([Cambio("marcador.csv", lambda t: (t or "") + "x\n"), Cambio("estado/nuevo.json", lambda t: "{}\n")],
                   "prueba")
    assert "nada escrito" in r and huella(raiz) == antes
    assert any("relanzaría" in p for p in ef.plan) and any("escribiría estado/nuevo.json" in p for p in ef.plan)


def test_guardar_en_main_se_niega_fuera_de_actions(raiz):
    ef = Efectos(Modo("cierre", True, "activo"), raiz, Ejecutor(), salida=lambda *_: None, entorno={})
    with pytest.raises(efectos.ErrorGuardado):
        ef.guardar([Cambio("marcador.csv", lambda t: t + "x")], "prueba")


def test_guardar_en_main_parte_de_main_aplica_y_sube(raiz):
    ej = Ejecutor()
    ef = Efectos(Modo("cierre", True, "activo"), raiz, ej, salida=lambda *_: None, entorno=ENTORNO_MAIN)
    assert ef.guardar([Cambio("estado/x.json", lambda t: "{}\n")], "prueba") == "guardado"
    pasos = [c[3] for c in ej.llamadas if c[0] == "git"]
    assert pasos == ["fetch", "reset", "status", "add", "-c", "push"] and (raiz / "estado/x.json").read_text() == "{}\n"
    commit = next(c for c in ej.llamadas if "commit" in c)
    assert commit[-1] == "[skip ci] prueba"
    vacio = Ejecutor(git_status="")
    ef = Efectos(Modo("cierre", True, "activo"), raiz, vacio, salida=lambda *_: None, entorno=ENTORNO_MAIN)
    assert ef.guardar([Cambio("estado/x.json", lambda t: None)], "prueba") == "nada que guardar"
    assert not [c for c in vacio.llamadas if "push" in c]


def test_guardar_seguro_no_tumba_el_flujo_si_el_push_falla(raiz, monkeypatch):
    monkeypatch.setattr(efectos.random, "uniform", lambda a, b: 0.0)
    ej = EjecutorSinPush()
    salidas = []
    ef = Efectos(Modo("cierre", True, "activo"), raiz, ej, salida=salidas.append, entorno=ENTORNO_MAIN)
    r = ef.guardar_seguro([Cambio("estado/x.json", lambda t: "{}\n")], "prueba")
    assert r.startswith("no se pudo guardar en main") and any(s.startswith("::warning::") for s in salidas)
    assert len([c for c in ej.llamadas if "push" in c]) == efectos.INTENTOS


@pytest.mark.parametrize("cambio", ["corrida", "pausa"])
def test_vigilante_vuelve_a_mirar_antes_de_relanzar(raiz, cambio):
    activar(raiz, "vigilante")
    ahora = datetime(2027, 1, 4, 19, 30, tzinfo=ZONA)
    _marcador_con_ultima(raiz, datetime(2027, 1, 4, 13, 0, tzinfo=ZONA))
    ej = _api_vigilante(ahora)
    corridas_iniciales = ej.api["workflows/fabrica.yml/runs"]
    llamadas = {"n": 0}

    class EjecutorQueCambia(Ejecutor):
        def __call__(self, cmd, check=False, capture_output=True, text=True, timeout=None):
            if list(cmd)[:2] == ["gh", "api"] and "actions/workflows/fabrica.yml/runs" in cmd[2]:
                llamadas["n"] += 1
                if cambio == "corrida" and llamadas["n"] > 1:      # arrancó una corrida mientras leía el log
                    self.api["workflows/fabrica.yml/runs"] = {"workflow_runs": [
                        corrida(1, 1, ahora, estado="in_progress")] + corridas_iniciales["workflow_runs"]}
            if cambio == "pausa" and list(cmd)[:2] == ["gh", "api"] and "contents/PAUSA" in cmd[2]:
                self.llamadas.append(list(cmd))
                return subprocess.CompletedProcess(list(cmd), 0, json.dumps({"sha": "abc"}), "")
            return super().__call__(cmd, check, capture_output, text, timeout)

    ej2 = EjecutorQueCambia(api=dict(ej.api), textos=dict(ej.textos))
    salidas = []
    assert vigilante.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej2, ahora,
                          salidas.append, dormir=lambda s: None) == 0
    assert not [c for c in ej2.llamadas if c[:3] == ["gh", "workflow", "run"]]
    assert any(s.startswith("no se relanza:") for s in salidas)


def test_un_push_sin_permiso_termina_en_rojo_sin_reintentar(raiz):
    ej = EjecutorSinPush(stderr="remote: error: GH006: Protected branch update failed for refs/heads/main.")
    salidas = []
    ef = Efectos(Modo("cierre", True, "activo"), raiz, ej, salida=salidas.append, entorno=ENTORNO_MAIN)
    r = ef.guardar_seguro([Cambio("estado/x.json", lambda t: "{}\n")], "prueba")
    assert "no tiene permiso" in r and ef.grave and any(s.startswith("::error::") for s in salidas)
    assert len([c for c in ej.llamadas if "push" in c]) == 1


def test_cierre_sin_permiso_para_subir_termina_en_rojo(raiz):
    activar(raiz, "cierre")
    _marcador_cierre(raiz)
    ahora = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)
    ej = EjecutorSinPush(stderr="remote: Permission to ksflores-cmyk/granja-clips.git denied to github-actions[bot].")
    salidas = []
    assert cierre.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej, ahora, salidas.append,
                       abrir_youtube=youtube_falso, abrir_gemini=gemini_429) == 1
    assert any(s.startswith("::error::") for s in salidas)


def test_antes_de_subir_pospone_sin_push(raiz):
    ej = Ejecutor()
    ef = Efectos(Modo("cierre", True, "activo"), raiz, ej, salida=lambda *_: None, entorno=ENTORNO_MAIN)
    r = ef.guardar([Cambio("estado/x.json", lambda t: "{}\n")], "prueba", antes_de_subir=lambda: "fábrica en curso")
    assert r == "pospuesto: fábrica en curso" and not [c for c in ej.llamadas if "push" in c]
    assert [c[3] for c in ej.llamadas if c[0] == "git"][-1] == "reset"           # deja la copia igual que main


# ---------------------------------------------------------------- vigilante: decisión

AHORA = datetime(2026, 12, 7, 15, 30, tzinfo=ZONA)
CFG_V = interruptor.POR_DEFECTO["vigilante"]


def sit(**k):
    base = dict(ahora=AHORA, ultima_toma=AHORA - timedelta(hours=1), tomas_hoy=3, pausada=False, motivo_pausa="",
                corridas=[corrida(1, 30, AHORA)], alertas=[], ciclos_hoy=[])
    base.update(k)
    return vigilante.Situacion(**base)


@pytest.mark.parametrize("cambios,estado,relanza", [
    ({}, "ok", False),
    ({"ultima_toma": AHORA + timedelta(minutes=30)}, "ok", False),                      # ya hay una programada
    ({"ultima_toma": AHORA - timedelta(hours=4)}, "relanzar", True),
    ({"ultima_toma": AHORA - timedelta(hours=4), "pausada": True, "motivo_pausa": "retiro"}, "pausada", False),
    ({"ultima_toma": AHORA - timedelta(hours=4),
      "corridas": [corrida(2, 2, AHORA, estado="in_progress"), corrida(1, 60, AHORA)]}, "en curso", False),
    ({"ultima_toma": AHORA - timedelta(hours=4),
      "corridas": [corrida(2, 60, AHORA, actor="github-actions[bot]")]}, "ya relanzada", False),
    ({"ultima_toma": AHORA - timedelta(hours=4),
      "corridas": [corrida(2, 200, AHORA, actor="github-actions[bot]"), corrida(3, 20, AHORA)]}, "relanzar", True),
    ({"ahora": AHORA.replace(hour=8, minute=30), "ultima_toma": AHORA - timedelta(days=1)}, "fuera de horario", False),
    ({"ahora": AHORA.replace(hour=22, minute=30), "ultima_toma": AHORA - timedelta(hours=8)}, "fuera de horario", False),
    # a las 10:30, la última toma de anoche: sólo cuenta desde las 09:00 (1.5 h)
    ({"ahora": AHORA.replace(hour=10, minute=30), "ultima_toma": AHORA.replace(hour=22) - timedelta(days=1),
      "corridas": [corrida(1, 20, AHORA.replace(hour=10, minute=30))]}, "ok", False),
    ({"ahora": AHORA.replace(hour=12, minute=30), "ultima_toma": AHORA.replace(hour=22) - timedelta(days=1),
      "corridas": [corrida(1, 20, AHORA.replace(hour=12, minute=30))]}, "relanzar", True),
])
def test_vigilante_decide(cambios, estado, relanza):
    d = vigilante.decidir(sit(**cambios), CFG_V)
    assert (d.estado, d.relanzar) == (estado, relanza), d.detalle


def test_vigilante_segunda_barrera_contra_el_bucle():
    gap = AHORA - timedelta(hours=4)
    # sin la marca de github-actions[bot]: una relanzada anotada en estado/vigilante.json basta
    d = vigilante.decidir(sit(ultima_toma=gap, relanzadas_anotadas=[AHORA - timedelta(minutes=60)]), CFG_V)
    assert d.estado == "ya relanzada"
    # y un workflow_dispatch fuera del minuto 0 (a mano o de otro) también cuenta como relanzada reciente
    d = vigilante.decidir(sit(ultima_toma=gap, corridas=[corrida(2, 23, AHORA, a_mano=True)]), CFG_V)
    assert d.estado == "ya relanzada"
    d = vigilante.decidir(sit(ultima_toma=gap, corridas=[corrida(2, 23, AHORA)]), CFG_V)     # cron-job.org: no
    assert d.estado == "relanzar"
    tarde = corrida(3, 23, AHORA, a_mano=True)
    tarde["created_at"] = tarde["created_at"][:14] + "04:50Z"       # cron-job.org con 4 min de retraso: tampoco
    assert not vigilante._es_relanzada(tarde)


def test_vigilante_anota_corridas_en_rojo_sin_disparo_y_alertas():
    d = vigilante.decidir(sit(corridas=[corrida(3, 200, AHORA, conclusion="failure"),
                                        corrida(2, 260, AHORA, conclusion="failure"), corrida(1, 320, AHORA)],
                              alertas=[{"number": 7, "title": "ALERTA ROJA: retiro"}]), CFG_V)
    claves = [k for k, _ in d.problemas]
    assert any(k.startswith("rojas-") for k in claves) and any(k.startswith("sin-disparo-") for k in claves)
    assert "alerta-7" in claves


def test_resumir_log_sin_modelo():
    log = "\n".join([
        "2026-12-07T21:00:30.1Z hueco 2026-12-07 16:00 en shorts, tiktok, reels",
        "2026-12-07T21:00:31.1Z trabajo=si",
        "2026-12-07T21:02:00.1Z descartado A en shorts: ya está en estado/vistos.txt",
        "2026-12-07T21:02:00.2Z descartado B en tiktok: ya está en estado/vistos.txt",
        "2026-12-07T21:02:00.3Z descartado C en reels: dura 6.8s, menos del mínimo 10s",
        "2026-12-07T21:03:00.1Z intento 1: D descartado: el clip trae subtítulos quemados del streamer (caja)",
        "2026-12-07T21:05:00.1Z tiktok: programada 6b1720795e784f6756d597cd para 2026-12-07T22:00:00.000Z",
        "2026-12-07T21:05:01.1Z Traceback (most recent call last):",
    ])
    r = vigilante.resumir_log(log)
    assert r["trabajo"] == "si" and r["descartes"][0] == ("ya está en estado/vistos.txt", 2)
    assert any("subtítulos quemados" in m for m, _ in r["descartes"]) and r["errores"]
    assert "programada" in r["resultados"][-1]


def _api_vigilante(ahora, ultima_corrida_min=30, en_curso=False):
    corridas = [corrida(10, ultima_corrida_min, ahora)]
    if en_curso:
        corridas.insert(0, corrida(11, 2, ahora, estado="in_progress"))
    return Ejecutor(api={"workflows/fabrica.yml/runs": {"workflow_runs": corridas},
                         "/runs/10/jobs": {"jobs": [{"id": 77, "name": "fabrica"}]}},
                    textos={"/jobs/77/logs": "2026-12-07T21:00:31.1Z trabajo=no\n"})


def _marcador_con_ultima(raiz, cuando: datetime):
    texto = (raiz / "marcador.csv").read_text(encoding="utf-8")
    fila = (f"toma-999-tiktok,999,{cuando:%Y-%m-%d},{cuando:%H:%M},tiktok,momentos,t-x,,Prueba,10,c,,,,,,,,,,,,,,"
            "origen:toma-999-tiktok buffer:aaaaaaaaaaaaaaaaaaaaaaaa,,\n")
    (raiz / "marcador.csv").write_text(texto + fila, encoding="utf-8")


# ---------------------------------------------------------------- LA prueba: activo false no escribe ni relanza

def test_con_activo_false_ningún_flujo_escribe_ni_relanza_ni_abre_issues(raiz):
    apagar(raiz)
    # Escenario que en activo SÍ escribiría, relanzaría y avisaría en los tres flujos.
    ahora_v = datetime(2027, 1, 4, 19, 30, tzinfo=ZONA)
    (raiz / "estado/radar.json").write_text(json.dumps({"fecha": "2027-01-03", "campanas": {
        "cr:aaaaaaaa-1111-4222-8333-444444444444": {"titulo": "Vieja", "url": "https://contentrewards.com/c/campaigns/x",
                                                   "fuente": "openclip-gta6", "ultimo_visto": "2027-01-01"}},
        "streamers": {"nadie": "2027-01-03"}, "ultimo_aviso": None}), encoding="utf-8")
    _marcador_con_ultima(raiz, datetime(2027, 1, 4, 13, 0, tzinfo=ZONA))   # 6.5 h sin toma
    antes = huella(raiz)
    salidas = []

    # Vigilante: relanzaría y anotaría.
    ej = _api_vigilante(ahora_v)
    assert vigilante.main([], raiz, entorno(GITHUB_EVENT_NAME="workflow_run"), ej, ahora_v, salidas.append,
                          dormir=lambda s: None) == 0
    assert any("relanzaría la fábrica" in s for s in salidas)
    assert ej.escrituras() == [] and huella(raiz) == antes

    # Cierre: con métricas nuevas de Buffer y YouTube, y Gemini respondiendo (lanzado a mano: el automático ni lee).
    ahora_c = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)
    _marcador_cierre(raiz)
    antes = huella(raiz)
    ej = Ejecutor()
    salidas.clear()
    env = entorno(GITHUB_EVENT_NAME="workflow_dispatch", BUFFER_API_KEY="clave-falsa-de-prueba", GEMINI_API_KEY="g",
                  YT_CLIENT_ID="a", YT_CLIENT_SECRET="b", YT_REFRESH_TOKEN="c")
    assert cierre.main([], raiz, env, ej, ahora_c, salidas.append, transporte_buffer=buffer_falso(ahora_c),
                       abrir_youtube=youtube_falso, abrir_gemini=gemini_ok(PROPUESTA)) == 0
    texto = "\n".join(salidas)
    assert "escribiría marcador.csv" in texto and "escribiría aprendizajes.md" in texto
    assert "escribiría estado/cierre-diario.md" in texto
    assert ej.escrituras() == [] and huella(raiz) == antes

    # Radar: una campaña nueva de GTA 6 que encaja (abriría el issue) y una vieja que cerró.
    ahora_r = datetime(2027, 1, 4, 10, 20, tzinfo=ZONA)
    ej = Ejecutor()
    salidas.clear()
    assert radar.main([], raiz, entorno(GITHUB_EVENT_NAME="workflow_run", GEMINI_API_KEY="g"), ej, ahora_r,
                      salidas.append, transporte_web=web_falsa(), abrir_gemini=gemini_429) == 0
    texto = "\n".join(salidas)
    assert "abriría el issue" in texto and "escribiría fuentes-candidatas.md" in texto
    assert "escribiría estado/radar.json" in texto
    assert ej.escrituras() == [] and huella(raiz) == antes


# ---------------------------------------------------------------- vigilante en activo

def test_vigilante_activo_relanza_una_sola_vez_y_anota(raiz):
    activar(raiz, "vigilante")
    ahora = datetime(2027, 1, 4, 19, 30, tzinfo=ZONA)
    _marcador_con_ultima(raiz, datetime(2027, 1, 4, 13, 0, tzinfo=ZONA))
    ej = _api_vigilante(ahora)
    salidas = []
    vigilante.main([], raiz, entorno(**ENTORNO_MAIN), ej, ahora, salidas.append, dormir=lambda s: None)
    relanzadas = [c for c in ej.llamadas if c[:3] == ["gh", "workflow", "run"]]
    assert relanzadas == [["gh", "workflow", "run", "fabrica.yml", "-R", REPO, "--ref", "main"]]
    datos = json.loads((raiz / vigilante.RUTA_ESTADO).read_text(encoding="utf-8"))
    assert datos["entradas"][-1]["estado"] in ("relanzada", "relanzaría")
    assert not [c for c in ej.llamadas if c[:3] == ["gh", "issue", "create"]]
    assert not (raiz / "PAUSA").exists()


def test_vigilante_activo_con_corrida_en_curso_no_relanza(raiz):
    activar(raiz, "vigilante")
    ahora = datetime(2027, 1, 4, 19, 30, tzinfo=ZONA)
    _marcador_con_ultima(raiz, datetime(2027, 1, 4, 13, 0, tzinfo=ZONA))
    ej = _api_vigilante(ahora, en_curso=True)
    vigilante.main([], raiz, entorno(**ENTORNO_MAIN), ej, ahora, lambda *_: None, dormir=lambda s: None)
    assert not [c for c in ej.llamadas if c[:3] == ["gh", "workflow", "run"]]


# ---------------------------------------------------------------- cierre

def _marcador_cierre(raiz):
    texto = (raiz / "marcador.csv").read_text(encoding="utf-8")
    filas = [
        "toma-901-shorts,901,2027-01-03,16:00,shorts,primeras_veces,t-uno,,Choque en el puente,10.0,c,"
        "https://youtube.com/shorts/AAAAAAAAAAA,,,,,,,,,,,,,origen:toma-901-shorts youtube:AAAAAAAAAAA,,",
        "toma-901-tiktok,901,2027-01-03,16:00,tiktok,primeras_veces,t-uno,,Choque en el puente,10.0,c,,,,,,,,,,,,,,"
        "origen:toma-901-tiktok buffer:bbbbbbbbbbbbbbbbbbbbbbbb,,",
        "toma-902-reels,902,2027-01-04,22:00,reels,momentos,t-dos,,Salto imposible,20.0,c,,,,,,,,,,,,,,"
        "origen:toma-902-reels buffer:cccccccccccccccccccccccc,,",
    ]
    (raiz / "marcador.csv").write_text(texto + "\n".join(filas) + "\n", encoding="utf-8")


PROPUESTA = {"leccion": "El choque con impacto en el primer segundo rinde más en Shorts.",
             "propuesta": ["Reservar los 2 Shorts del día para choques.", "Probar 10 s en Reels."]}


def buffer_falso(ahora):
    def transporte(metodo, url, encabezados, cuerpo, tiempo):
        assert url == "https://api.buffer.com" and "clave-falsa" in encabezados["Authorization"]
        q = json.loads(cuerpo)["query"]
        assert "status: [sent]" in q and "metrics { type value }" in q
        lectura = (ahora - timedelta(hours=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        nodos = [
            {"id": "bbbbbbbbbbbbbbbbbbbbbbbb", "sentAt": "2027-01-03T22:00:40Z", "dueAt": "2027-01-03T22:00:00Z",
             "metricsUpdatedAt": lectura, "metrics": [{"type": "views", "value": 812}, {"type": "reactions", "value": 9},
                                                       {"type": "averageTimeWatched", "value": 6.456}]},
            # recién enviado: la lectura es de antes de publicar, no cuenta
            {"id": "cccccccccccccccccccccccc", "sentAt": "2027-01-05T04:00:40Z", "dueAt": "2027-01-05T04:00:00Z",
             "metricsUpdatedAt": "2027-01-05T03:10:00Z", "metrics": [{"type": "views", "value": 0}]},
        ]
        datos = {"data": {"posts": {"edges": [{"node": n} for n in nodos],
                                    "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        return 200, {}, json.dumps(datos).encode()
    return transporte


def youtube_falso(req, timeout=None):
    if "oauth2" in req.full_url:
        return Respuesta(json.dumps({"access_token": "tok"}).encode())
    assert "part=statistics" in req.full_url and "AAAAAAAAAAA" in req.full_url
    return Respuesta(json.dumps({"items": [{"id": "AAAAAAAAAAA", "statistics": {
        "viewCount": "1500", "likeCount": "21", "commentCount": "2"}}]}).encode())


def test_columna_por_horas():
    assert cierre.columna(11.9) is None and cierre.columna(12) == "vistas_12h"
    assert cierre.columna(23.9) == "vistas_12h" and cierre.columna(24) == "vistas_24h"
    assert cierre.columna(71.9) == "vistas_24h" and cierre.columna(72) == "vistas_72h"


def _lectura(horas, vistas, **m):
    pub = datetime(2027, 1, 3, 22, 0, tzinfo=timezone.utc)
    return cierre.Lectura("buffer", pub, pub + timedelta(hours=horas), {"views": vistas, **m})


def test_actualizar_fila_no_inventa_ni_baja():
    fila = {"vistas_12h": "", "vistas_24h": "500", "vistas_72h": "", "likes": "", "visto_medio_s": "", "notas": "x",
            "compartidos": "", "comentarios": "", "guardados": "", "seguidores": ""}
    dia = date(2027, 1, 4)
    assert cierre.actualizar_fila(fila, _lectura(5, 300), dia) == {}                          # < 12 h: no toca la fila
    assert "vistas_24h" not in cierre.actualizar_fila(fila, _lectura(30, 0), dia)              # 0 = sin dato
    assert "vistas_24h" not in cierre.actualizar_fila(fila, _lectura(30, 400), dia)            # nunca baja
    c = cierre.actualizar_fila(fila, _lectura(30, 900, reactions=7, averageTimeWatched=6.5), dia)
    assert c["vistas_24h"] == "900" and c["likes"] == "7" and c["visto_medio_s"] == "6.5"
    fila["notas"] = c["notas"]
    assert cierre.actualizar_fila(fila, _lectura(30, 900), dia) == {}                          # misma lectura: nada


def test_aplicar_marcador_conserva_los_bytes_de_las_demás_filas():
    texto = (RAIZ_REAL / "marcador.csv").read_text(encoding="utf-8")
    filas = cierre.filas_marcador(texto)
    f = filas[-1]
    nuevo = cierre.aplicar_marcador({(f["id_clip"], f["plataforma"]): {"vistas_12h": "123", "notas": "n"}})(texto)
    a, b = texto.splitlines(), nuevo.splitlines()
    assert len(a) == len(b) and a[:-1] == b[:-1] and a[0] == b[0] and a[-1] != b[-1]


def test_aprendizajes_van_antes_de_reglas_y_no_se_duplican():
    texto = (RAIZ_REAL / "aprendizajes.md").read_text(encoding="utf-8")
    dia = date(2027, 1, 4)
    lineas = [f"- 2027-01-04 {cierre.MARCA}: línea {i}" for i in range(3)]
    prop = "- 2027-01-04 (propuesta, no aplicada; cierre sin Claude, Gemini x): (1) algo"
    uno = cierre.aplicar_aprendizajes(lineas, prop, dia)(texto)
    dos = cierre.aplicar_aprendizajes(lineas, prop, dia)(uno)
    assert dos is None                                             # re-correr el mismo día no cambia nada
    partes = uno.split("## Reglas vigentes")
    assert all(l in partes[0] for l in lineas) and partes[1].rstrip().endswith("(1) algo")
    assert uno.count("línea 0") == 1


def test_cierre_diario_md_más_nuevo_arriba_y_reemplaza_el_mismo_día():
    s1 = "## 2027-01-03\n\n- uno\n"
    s2 = "## 2027-01-04\n\n- dos\n"
    t = cierre.aplicar_cierre(s1, date(2027, 1, 3))(None)
    t = cierre.aplicar_cierre(s2, date(2027, 1, 4))(t)
    assert t.index("## 2027-01-04") < t.index("## 2027-01-03") and t.startswith("# Cierre diario")
    t2 = cierre.aplicar_cierre("## 2027-01-04\n\n- dos bis\n", date(2027, 1, 4))(t)
    assert t2.count("## 2027-01-04") == 1 and "dos bis" in t2 and "- uno" in t2
    assert cierre.ya_cerrado(t2, date(2027, 1, 4)) and not cierre.ya_cerrado(t2, date(2027, 1, 5))


def test_dia_a_cerrar():
    assert cierre.dia_a_cerrar(datetime(2027, 1, 4, 23, 5, tzinfo=ZONA), "23:00") == date(2027, 1, 4)
    assert cierre.dia_a_cerrar(datetime(2027, 1, 5, 7, 17, tzinfo=ZONA), "23:00") == date(2027, 1, 4)


def test_cierre_activo_escribe_métricas_aprendizajes_y_resumen(raiz):
    activar(raiz, "cierre")
    _marcador_cierre(raiz)
    ahora = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)
    env = entorno(**ENTORNO_MAIN, BUFFER_API_KEY="clave-falsa-de-prueba", GEMINI_API_KEY="g", YT_CLIENT_ID="a",
                  YT_CLIENT_SECRET="b", YT_REFRESH_TOKEN="c", GITHUB_EVENT_NAME="workflow_run")
    ej = Ejecutor()
    salidas = []
    cierre.main([], raiz, env, ej, ahora, salidas.append, transporte_buffer=buffer_falso(ahora),
                abrir_youtube=youtube_falso, abrir_gemini=gemini_ok(PROPUESTA))
    filas = {(f["id_clip"], f["plataforma"]): f for f in cierre.filas_marcador((raiz / "marcador.csv").read_text())}
    tt = filas[("toma-901-tiktok", "tiktok")]
    assert tt["vistas_24h"] == "812" and tt["likes"] == "9" and tt["visto_medio_s"] == "6.46"
    yt = filas[("toma-901-shorts", "shorts")]
    assert yt["vistas_24h"] == "1500" and yt["likes"] == "21" and "youtube 2027-01-04 cierre sin Claude" in yt["notas"]
    assert filas[("toma-902-reels", "reels")]["vistas_12h"] == ""                 # lectura vieja: no se escribe
    apr = (raiz / "aprendizajes.md").read_text(encoding="utf-8")
    assert f"- 2027-01-04 {cierre.MARCA}: gancho y pilar" in apr and "(propuesta, no aplicada; cierre sin Claude" in apr
    resumen = (raiz / cierre.RUTA_CIERRE).read_text(encoding="utf-8")
    assert "## 2027-01-04" in resumen and "Para el Cuartel" in resumen and "El choque con impacto" in resumen
    assert any(c[:2] == ["git", "-C"] and "push" in c for c in ej.llamadas)
    # ya cerrado: la siguiente corrida sale sin leer nada
    ej2 = Ejecutor()
    salidas.clear()
    cierre.main([], raiz, env, ej2, ahora + timedelta(minutes=50), salidas.append,
                transporte_buffer=lambda *a: pytest.fail("no debe leer Buffer"))
    assert any("ya estaba cerrado" in s for s in salidas) and ej2.llamadas == []


def test_aprendizajes_siempre_tres_líneas():
    st = {"lecturas": 0, "tomas": (70, 72)}
    lineas = cierre.lineas_aprendizajes(st, date(2027, 1, 4))
    assert len(lineas) == 3 and all(x.startswith("- 2027-01-04") for x in lineas)


def test_el_marcador_se_recalcula_sobre_el_de_main_y_no_pisa_a_la_fábrica(raiz):
    _marcador_cierre(raiz)
    texto = (raiz / "marcador.csv").read_text(encoding="utf-8")
    lista = cierre.filas_marcador(texto)
    fila = next(f for f in lista if f["id_clip"] == "toma-901-shorts")
    publicado = cierre.momento(fila)
    lect = {"AAAAAAAAAAA": cierre.Lectura("youtube", publicado, publicado + timedelta(hours=30),
                                          {"views": 900.0})}
    aplicar = cierre.recalcular_marcador(lect, date(2027, 1, 4), publicado - timedelta(hours=1),
                                         publicado + timedelta(hours=40))
    # Entre el primer intento y el reintento, otro proceso subió una lectura mayor y una nota.
    fila["vistas_24h"] = "1200"
    fila["notas"] = (fila.get("notas") or "") + "; nota de la fábrica"
    main_ahora = cierre.a_texto(lista, cierre.cabecera(texto))
    nuevo = {f["id_clip"]: f for f in cierre.filas_marcador(aplicar(main_ahora) or main_ahora)}["toma-901-shorts"]
    assert nuevo["vistas_24h"] == "1200" and "nota de la fábrica" in nuevo["notas"]


def test_cierre_lee_96_h_para_que_la_toma_de_hace_3_días_llene_sus_72_h(raiz):
    activar(raiz, "cierre")
    texto = (raiz / "marcador.csv").read_text(encoding="utf-8")
    fila = ("toma-899-shorts,899,2027-01-01,22:00,shorts,primeras_veces,t-uno,,Vieja,10.0,c,"
            "https://youtube.com/shorts/AAAAAAAAAAA,,,,,,,,,,,,,origen:toma-899-shorts youtube:AAAAAAAAAAA,,")
    (raiz / "marcador.csv").write_text(texto + fila + "\n", encoding="utf-8")
    ahora = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)                  # 73 h después de publicar
    env = entorno(**ENTORNO_MAIN, YT_CLIENT_ID="a", YT_CLIENT_SECRET="b", YT_REFRESH_TOKEN="c",
                  GITHUB_EVENT_NAME="workflow_run")
    assert cierre.main([], raiz, env, Ejecutor(), ahora, lambda *_: None, abrir_youtube=youtube_falso,
                       abrir_gemini=gemini_429) == 0
    filas = {(f["id_clip"], f["plataforma"]): f for f in cierre.filas_marcador((raiz / "marcador.csv").read_text())}
    assert filas[("toma-899-shorts", "shorts")]["vistas_72h"] == "1500"


def test_cierre_sin_cupo_de_gemini_dice_sin_lectura_hoy_y_termina_en_verde(raiz):
    apagar(raiz)
    _marcador_cierre(raiz)
    ahora = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)
    env = entorno(BUFFER_API_KEY="clave-falsa-de-prueba", GEMINI_API_KEY="g", GITHUB_EVENT_NAME="workflow_dispatch")
    salidas = []
    assert cierre.main([], raiz, env, Ejecutor(), ahora, salidas.append, transporte_buffer=buffer_falso(ahora),
                       abrir_youtube=youtube_falso, abrir_gemini=gemini_429) == 0
    texto = "\n".join(salidas)
    assert "Lección: sin lectura hoy (" in texto and "HTTP 429" in texto


@pytest.mark.parametrize("hora", [15, 23])
def test_cierre_en_ensayo_automático_no_gasta_cuota_ni_en_su_hora(raiz, hora):
    apagar(raiz)
    salidas = []
    env = entorno(GITHUB_EVENT_NAME="workflow_run", BUFFER_API_KEY="k", GEMINI_API_KEY="g")
    assert cierre.main([], raiz, env, Ejecutor(), datetime(2027, 1, 4, hora, 10, tzinfo=ZONA), salidas.append,
                       transporte_buffer=lambda *a: pytest.fail("no debe leer Buffer"),
                       abrir_youtube=lambda *a, **k: pytest.fail("no debe leer YouTube"),
                       abrir_gemini=lambda *a, **k: pytest.fail("no debe llamar a Gemini")) == 0
    assert any("ensayo automático: no se lee nada" in s for s in salidas)


def test_radar_en_ensayo_automático_lee_páginas_sin_gemini(raiz):
    apagar(raiz)
    salidas = []
    env = entorno(GITHUB_EVENT_NAME="workflow_run", GEMINI_API_KEY="g")
    assert radar.main([], raiz, env, Ejecutor(), datetime(2027, 1, 4, 10, 20, tzinfo=ZONA), salidas.append,
                      transporte_web=web_falsa(), abrir_gemini=lambda *a, **k: pytest.fail("no debe llamar a Gemini")) == 0
    assert any(s.startswith("Radar 2027-01-04:") for s in salidas)


# ---------------------------------------------------------------- radar

def test_parse_openclip():
    revisado, cs = radar.parse_openclip((DATOS / "openclip-gta6.md").read_text(encoding="utf-8"), "openclip-gta6",
                                        "GTA 6")
    assert revisado == "7 December 2026, 12:00 UTC" and len(cs) == 4
    issues, arthur, vice, pozo = cs
    assert issues["titulo"] == "ISSUES [GTA EDITS]" and issues["id"] == "t:issues [gta edits]"
    assert arthur["id"] == "cr:6e9ca548-f36c-42c2-abc0-61f89b4b53ba" and arthur["clippers"] == 2
    assert (arthur["tarifa"], arthur["usado"], arthur["total"]) == (1.5, 626, 5000) and radar.valor(arthur) == 6561
    assert vice["tarifa"] == 1.2 and vice["redes"] == "TikTok, Instagram, YouTube"
    assert pozo["pozo"] == 10000 and radar.valor(pozo) is None


def test_parse_pagina_lee_las_tarjetas_sin_modelo():
    html = ('<a href="/c/campaigns/749b47da-47bb-4122-8bb3-1b4a60d8f0d5"><span>Bounty</span><span>Verified</span>'
            '<h3>Turning GTA Characters Into Cash</h3><b>$433</b><i>/$12.6K</i><b>$1.50</b><i>/1K</i></a>'
            '<a href="/c/campaigns/dd617572-f0f7-4754-8df5-4c0deb81763a"><span>Reach</span>'
            '<h3>$5,000 Lauren Hamden GTA 6 Clipping Campaign</h3><b>$687/$5K</b><b>$1.50/1K</b></a>'
            '<script>"/c/campaigns/ffffffff-bbbb-4ccc-8ddd-eeeeeeeeeeee"</script>')
    cs, texto = radar.parse_pagina(html, "https://contentrewards.com/c/discover/gtavi", "cr-gtavi", "GTA 6")
    assert [c["titulo"] for c in cs] == ["Turning GTA Characters Into Cash", "$5,000 Lauren Hamden GTA 6 Clipping Campaign"]
    assert (cs[0]["usado"], cs[0]["total"], cs[0]["tarifa"]) == (433, 12600, 1.5) and cs[1]["total"] == 5000
    assert "Turning GTA" in texto


def test_excluida_por_palabra_suelta():
    palabras = ["bet", "music", "logo"]
    assert radar.excluida({"titulo": "Better Call GTA"}, palabras) is None
    assert radar.excluida({"titulo": "GTA VI Logo Campaign"}, palabras) == "logo"
    assert radar.excluida({"titulo": "Count Up", "etiquetas": ["Music"]}, palabras) == "music"


def web_falsa(fallan=()):
    pagina = ('<a href="/c/campaigns/6e9ca548-f36c-42c2-abc0-61f89b4b53ba"><h3>GTA Clips (AArthurTV)</h3>'
              '<b>$626/$5K</b><b>$1.50/1K</b></a>')
    def transporte(metodo, url, encabezados, cuerpo, tiempo):
        if any(f in url for f in fallan):
            return 404, {}, b""
        if "openclip" in url:
            return 200, {}, (DATOS / "openclip-gta6.md").read_bytes()
        return 200, {}, pagina.encode()
    return transporte


def test_radar_activo_avisa_una_vez_y_escribe_top5(raiz):
    activar(raiz, "radar")
    (raiz / "estado/radar.json").write_text(json.dumps({"fecha": "2027-01-03", "campanas": {
        "cr:aaaaaaaa-1111-4222-8333-444444444444": {"titulo": "Vieja", "url": "https://x", "fuente": "openclip-gta6",
                                                   "ultimo_visto": "2027-01-01"}}, "streamers": {"nadie": "2027-01-03"}}),
        encoding="utf-8")
    ahora = datetime(2027, 1, 4, 10, 20, tzinfo=ZONA)
    ej = Ejecutor()
    salidas = []
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run", GEMINI_API_KEY="g"), ej, ahora,
               salidas.append, transporte_web=web_falsa(), abrir_gemini=gemini_429)
    issues = [c for c in ej.llamadas if c[:3] == ["gh", "issue", "create"]]
    assert len(issues) == 1 and "Vice City Streamers" in " ".join(issues[0])
    cand = (raiz / "fuentes-candidatas.md").read_text(encoding="utf-8")
    assert "## Top 5 de hoy (2027-01-04)" in cand and "## Radar del 2027-01-04 (sin Claude)" in cand
    assert cand.index("Vice City Streamers") < cand.index("ISSUES [GTA EDITS]")     # 1.20 × 3 700 > 1.00 × 1 487
    estado = json.loads((raiz / "estado/radar.json").read_text(encoding="utf-8"))
    assert estado["fecha"] == "2027-01-04" and estado["ultimo_aviso"] == "2027-01-04"
    assert estado["campanas"]["cr:aaaaaaaa-1111-4222-8333-444444444444"].get("cerrada") == "2027-01-04"
    # misma mañana: ya corrió, no vuelve a leer ni a avisar
    ej2 = Ejecutor()
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej2, ahora + timedelta(hours=1),
               lambda *_: None, transporte_web=lambda *a: pytest.fail("no debe leer"))
    assert ej2.llamadas == []


def test_radar_sin_ninguna_fuente_no_pisa_el_top5_y_reintenta(raiz):
    activar(raiz, "radar")
    antes = huella(raiz)
    ej = Ejecutor()
    salidas = []
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej,
               datetime(2027, 1, 4, 10, 20, tzinfo=ZONA), salidas.append,
               transporte_web=web_falsa(fallan=("openclip", "contentrewards", "clipeamos")))
    assert huella(raiz) == antes and ej.escrituras() == [] and any("se reintenta" in s for s in salidas)


def test_radar_una_página_sin_campañas_no_cuenta_como_leída(raiz):
    activar(raiz, "radar")
    antes = huella(raiz)
    salidas = []
    def web(metodo, url, encabezados, cuerpo, tiempo):
        return (404, {}, b"") if "openclip" in url else (200, {}, b"<html><body>Cargando...</body></html>")
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), Ejecutor(),
               datetime(2027, 1, 4, 10, 20, tzinfo=ZONA), salidas.append, transporte_web=web, abrir_gemini=gemini_429)
    assert huella(raiz) == antes and any("se reintenta" in s for s in salidas)


def _radar_con_ayer(raiz):
    activar(raiz, "radar")
    (raiz / "estado/radar.json").write_text(json.dumps({"fecha": "2027-01-03", "campanas": {
        "cr:aaaaaaaa-1111-4222-8333-444444444444": {"titulo": "Vieja", "url": "https://x", "fuente": "openclip-gta6",
                                                   "ultimo_visto": "2027-01-03"}}, "streamers": {"x": "2027-01-03"}}),
        encoding="utf-8")


def test_radar_abre_el_issue_después_de_guardar_y_no_si_no_pudo_guardar(raiz, monkeypatch):
    _radar_con_ayer(raiz)
    ahora = datetime(2027, 1, 4, 10, 20, tzinfo=ZONA)
    env = entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run")
    ej = Ejecutor()
    radar.main([], raiz, env, ej, ahora, lambda *_: None, transporte_web=web_falsa(), abrir_gemini=gemini_429)
    push = next(i for i, c in enumerate(ej.llamadas) if c[0] == "git" and "push" in c)
    issue = next(i for i, c in enumerate(ej.llamadas) if c[:3] == ["gh", "issue", "create"])
    assert push < issue
    # push rechazado: ni issue ni flujo en rojo; la próxima corrida lo intenta de nuevo
    monkeypatch.setattr(efectos.random, "uniform", lambda a, b: 0.0)
    _radar_con_ayer(raiz)
    ej = EjecutorSinPush()
    salidas = []
    assert radar.main([], raiz, env, ej, ahora, salidas.append, transporte_web=web_falsa(),
                      abrir_gemini=gemini_429) == 0
    assert not [c for c in ej.llamadas if c[:3] == ["gh", "issue", "create"]]
    assert any(s.startswith("::warning::no se pudo guardar") for s in salidas)


def test_top_marca_sin_verificar_lo_que_sólo_vio_gemini():
    c = {"titulo": "Clipeamos GTA", "url": "https://www.clipeamos.com/", "tarifa": 1.0, "total": 1000.0, "usado": 0.0,
         "fuente": "clipeamos", "solo_modelo": True}
    assert "sin verificar: sólo la vio Gemini" in radar.seccion_top(date(2027, 1, 4), [c], ["x"])


def test_el_aviso_no_menciona_a_nadie():
    assert radar.sin_menciones("Clips de @streamer y (@otra)") == "Clips de @\u2060streamer y (@\u2060otra)"
    assert radar.sin_menciones("sin arroba") == "sin arroba"
    texto = "[x](https://x.com/@usuario) y correo@ejemplo.com"
    assert radar.sin_menciones(texto) == texto                      # URLs y correos, intactos


def test_radar_si_no_puede_abrir_el_issue_termina_en_rojo_con_el_aviso_en_el_log(raiz):
    _radar_con_ayer(raiz)
    ej = EjecutorSinIssue()
    salidas = []
    assert radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej,
                      datetime(2027, 1, 4, 10, 20, tzinfo=ZONA), salidas.append, transporte_web=web_falsa(),
                      abrir_gemini=gemini_429) == 1
    log = "\n".join(salidas)
    assert "::error::no se pudo abrir el issue de aviso" in log and "Vice City Streamers" in log


def test_otro_idioma_y_descartadas_fuera_del_top():
    cfg = yaml.safe_load((RAIZ_REAL / "config/granja-sin-claude.yml").read_text(encoding="utf-8"))["radar"]
    idiomas = cfg["excluir_idiomas"]
    assert radar.otro_idioma({"titulo": "Call of Duty MW4 (en Français)"}, idiomas) == "otro idioma"
    assert radar.otro_idioma({"titulo": "Call of Duty MW4 عربي V2"}, idiomas) == "otro idioma"
    assert radar.otro_idioma({"titulo": "GTA 6 Clipping en español"}, idiomas) is None
    assert radar.otro_idioma({"titulo": "Brasileirão highlights"}, idiomas) is None    # palabra suelta, no prefijo
    turning = {"id": "cr:749b47da-47bb-4122-8bb3-1b4a60d8f0d5", "titulo": "Turning GTA Characters Into Cash"}
    assert radar.descartada(turning, cfg["descartadas"]) == "descartada (IA)"
    assert radar.descartada({"id": "cr:6e9ca548-f36c-42c2-abc0-61f89b4b53ba", "titulo": "GTA Clips"},
                            cfg["descartadas"]) is None
    assert radar.descartada({"id": "t:x", "titulo": "Otra Cosa"}, {"otra cosa": "logo"}) == "descartada (logo)"


def test_radar_primera_corrida_es_línea_base_sin_aviso(raiz):
    activar(raiz, "radar")
    ej = Ejecutor()
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej,
               datetime(2027, 1, 4, 10, 20, tzinfo=ZONA), lambda *_: None, transporte_web=web_falsa(),
               abrir_gemini=gemini_429)
    assert not [c for c in ej.llamadas if c[:3] == ["gh", "issue", "create"]]
    assert "línea base" in (raiz / "fuentes-candidatas.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- workflows

@pytest.mark.parametrize("archivo,modulo", [("vigilante.yml", "vigilante"), ("cierre-diario.yml", "cierre"),
                                            ("radar.yml", "radar")])
def test_workflows_enganchados_a_la_fábrica_con_respaldo_y_ensayo(archivo, modulo):
    wf = yaml.safe_load((FLUJOS / archivo).read_text(encoding="utf-8"))
    on = wf[True]
    assert on["workflow_run"] == {"workflows": ["fabrica"], "types": ["completed"]}
    assert on["schedule"] and on["workflow_dispatch"]["inputs"]["ensayo"]["default"] is True
    assert "fabrica/sin_claude/**" in on["pull_request"]["paths"]
    job = next(iter(wf["jobs"].values()))
    assert job["timeout-minutes"] <= 12 and "concurrency" in wf
    assert "head_branch == 'main'" in job["if"]
    assert "github.event_name == 'pull_request'" in job["env"]["GRANJA_ENSAYO"]
    pasos = " ".join(p.get("run", "") for p in job["steps"])
    assert f"python -m fabrica.sin_claude.{modulo}" in pasos
    texto = (FLUJOS / archivo).read_text(encoding="utf-8")
    for prohibido in ("rm PAUSA", "> PAUSA", "git rm", "retiros.md", "workflows/fabrica.yml", "largo.yml",
                      "auto-fusion", "puerta.yml", "secrets: inherit"):
        assert prohibido not in texto


def test_respaldos_del_cierre_cuando_la_fábrica_ya_terminó():
    on = yaml.safe_load((FLUJOS / "cierre-diario.yml").read_text(encoding="utf-8"))[True]
    assert [c["cron"].split()[0] for c in on["schedule"]] == ["50", "50"]


def test_permisos_mínimos_por_flujo():
    permisos = {a: yaml.safe_load((FLUJOS / a).read_text(encoding="utf-8"))["permissions"]
                for a in ("vigilante.yml", "cierre-diario.yml", "radar.yml")}
    assert permisos["vigilante.yml"].get("actions") == "write" and "issues" in permisos["vigilante.yml"]
    assert permisos["cierre-diario.yml"] == {"contents": "write", "actions": "read", "issues": "read"}
    assert permisos["radar.yml"]["issues"] == "write" and "actions" not in permisos["radar.yml"]


@pytest.mark.parametrize("archivo", ["vigilante.yml", "cierre-diario.yml", "radar.yml"])
def test_en_una_pr_el_ensayo_no_recibe_secretos(archivo):
    job = next(iter(yaml.safe_load((FLUJOS / archivo).read_text(encoding="utf-8"))["jobs"].values()))
    con_secreto = {k: v for k, v in job["env"].items() if "secrets." in str(v)}
    for nombre, valor in con_secreto.items():
        assert valor == f"${{{{ github.event_name != 'pull_request' && secrets.{nombre} || '' }}}}", nombre
    if archivo != "vigilante.yml":
        assert con_secreto                                      # cierre y radar sí usan secretos fuera de las PR


def test_radar_no_avisa_dos_veces_el_mismo_día(raiz):
    activar(raiz, "radar")
    (raiz / "estado/radar.json").write_text(json.dumps({"fecha": "2027-01-03", "campanas": {
        "cr:aaaaaaaa-1111-4222-8333-444444444444": {"titulo": "Vieja", "url": "https://x", "fuente": "openclip-gta6",
                                                   "ultimo_visto": "2027-01-03"}}, "streamers": {"x": "2027-01-03"}}),
        encoding="utf-8")
    hoy = [{"number": 5, "title": "Radar 2027-01-04: algo", "created_at": "2027-01-04T16:30:00Z"}]
    ej = Ejecutor(api={"labels=radar": hoy})
    salidas = []
    radar.main([], raiz, entorno(**ENTORNO_MAIN, GITHUB_EVENT_NAME="workflow_run"), ej,
               datetime(2027, 1, 4, 10, 40, tzinfo=ZONA), salidas.append, transporte_web=web_falsa(),
               abrir_gemini=gemini_429)
    assert not [c for c in ej.llamadas if c[:3] == ["gh", "issue", "create"]]
    assert "ya hubo aviso hoy" in (raiz / "fuentes-candidatas.md").read_text(encoding="utf-8")


def test_radar_lo_que_sólo_ve_gemini_no_entra_al_top_ni_al_aviso():
    modo = Modo("radar", False, "prueba", interruptor.POR_DEFECTO["radar"], interruptor.POR_DEFECTO["gemini"])
    abrir = gemini_ok({"campanas": [{"titulo": "GTA 6 Clipping Inventada", "url": None, "tarifa_por_mil": 3,
                                     "usado": 1, "total": 9000, "juego_o_tema": "GTA 6"}]})
    cs, nota = radar.completar_con_gemini([], "texto de la página", "clipeamos", None, modo, "g", abrir)
    assert len(cs) == 1 and cs[0]["solo_modelo"] is True and "Gemini" in nota
    # con ids leídos por código, el modelo sólo completa huecos y no puede crear campañas nuevas
    base = radar._tarjeta("749b47da-47bb-4122-8bb3-1b4a60d8f0d5", ["Bounty"], "cr-gtavi", "GTA 6")
    abrir = gemini_ok({"campanas": [
        {"titulo": "Turning GTA Characters Into Cash", "url": "/c/campaigns/749b47da-47bb-4122-8bb3-1b4a60d8f0d5",
         "tarifa_por_mil": 1.5, "usado": 433, "total": 12600},
        {"titulo": "Otra", "url": "/c/campaigns/00000000-0000-4000-8000-000000000000", "tarifa_por_mil": 9}]})
    cs, _ = radar.completar_con_gemini([base], "texto", "cr-gtavi", "GTA 6", modo, "g", abrir)
    assert [c["id"] for c in cs] == ["cr:749b47da-47bb-4122-8bb3-1b4a60d8f0d5"]
    assert cs[0]["titulo"] == "Turning GTA Characters Into Cash" and radar.valor(cs[0]) == 1.5 * (12600 - 433)


def test_radar_sin_cupo_de_gemini_deja_la_página_sin_lectura_y_sigue():
    modo = Modo("radar", False, "prueba", interruptor.POR_DEFECTO["radar"], interruptor.POR_DEFECTO["gemini"])
    base = radar._tarjeta("749b47da-47bb-4122-8bb3-1b4a60d8f0d5", [], "cr-gtavi", "GTA 6")
    cs, nota = radar.completar_con_gemini([base], "texto", "cr-gtavi", "GTA 6", modo, "g", gemini_429)
    assert cs == [base] and nota.startswith("sin lectura hoy")


def test_al_top_sólo_van_campañas_de_juegos():
    palabras = ["gaming", "pokemon", "sega"]
    assert radar.es_juego({"titulo": "Pokemon Clipping !"}, palabras)
    assert radar.es_juego({"titulo": "Cualquiera", "juego": "GTA 6"}, palabras)
    assert not radar.es_juego({"titulo": "Samsung Galaxy Foldable Phone Clipping Campaign"}, palabras)
    assert radar.excluida_plataforma({"plataforma": "Clipster"}, ["Clipster"]) == "Clipster"
    modo = Modo("radar", False, "prueba", interruptor.POR_DEFECTO["radar"], interruptor.POR_DEFECTO["gemini"])
    cs = [{"id": "cr:a", "titulo": "Elijah Connor Clipping"}, {"id": "cr:b", "titulo": "TJR $100,000 Clipping"},
          {"id": "cr:c", "titulo": "Metallica [8557]", "juego": "GTA 6"}]
    # numeradas por valor (todas sin valor: quedan en su orden): 1 Elijah, 2 TJR, 3 Metallica; 9 no existe
    nota = radar.clasificar_temas(cs, modo, "g", gemini_ok({"juego": [1, 9], "musica": ["3"], "otro": [2]}))
    assert [c.get("tema") for c in cs] == ["juego", "otro", "musica"] and "1 de juegos, 1 de canciones" in nota
    assert radar.es_juego(cs[0], palabras) and not radar.es_juego(cs[2], palabras)    # manda Gemini sobre la fuente
    sin = [{"id": "cr:a", "titulo": "Elijah Connor Clipping"}]
    assert radar.clasificar_temas(sin, modo, "g", gemini_429).startswith("temas sin clasificar: sin lectura hoy")
    assert "tema" not in sin[0]
    assert radar.RE_CANCION.search("KSHMR ft. Sarah Herz – My Baby's Gone | Clipping")
    assert radar.RE_CANCION.search("Use GTA Clips for 'White Basil' by Irys in Blue")
    assert not radar.RE_CANCION.search("Call of Duty MW4 (en Français)")
    assert radar.id_de("X", "https://www.clipster.com/discover?openedCampaignId=0ac597fe-3459-4c0f-ab2a-0673ac5b43bd") \
        == "cs:0ac597fe-3459-4c0f-ab2a-0673ac5b43bd"


def test_cierre_activo_espera_si_la_fábrica_está_corriendo(raiz):
    activar(raiz, "cierre")
    _marcador_cierre(raiz)
    antes = huella(raiz)
    ahora = datetime(2027, 1, 4, 23, 10, tzinfo=ZONA)
    ej = Ejecutor(api={"workflows/fabrica.yml/runs": {"workflow_runs": [corrida(5, 1, ahora, estado="in_progress")]}})
    salidas = []
    cierre.main([], raiz, entorno(**ENTORNO_MAIN, BUFFER_API_KEY="clave-falsa-de-prueba", GITHUB_EVENT_NAME="workflow_run"),
                ej, ahora, salidas.append, transporte_buffer=buffer_falso(ahora), abrir_youtube=youtube_falso,
                abrir_gemini=gemini_429)
    assert any("fábrica en curso" in s for s in salidas) and huella(raiz) == antes and ej.escrituras() == []
