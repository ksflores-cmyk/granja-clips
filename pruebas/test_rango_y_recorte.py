"""4 dic 2026: dos arreglos de la corrida de las 8:00 que se quedó sin toma.

1. Una fuente de rango completo (OBS en «Completo») salía yuvj420p y la puerta de estilo la rechazaba gastando la fuente.
   Desde ffmpeg 7.1 el rango se negocia aparte del formato, así que `format=yuv420p` ya no basta: la salida pasa por
   `SALIDA_TV` (`scale=out_range=tv,format=yuv420p`).
2. Gemini devolvió recortes de 4,5 s y 9 s en clips de 30 s y la fuente se gastaba. Ahora se toma más fuente hasta el
   mínimo (primero hacia delante, sin mover el inicio) cuando la fuente da para eso.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import RAIZ_REAL
from fabrica import ojos
from fabrica.editar import componer as mod_componer
from fabrica.editar import historia as mod_historia
from fabrica.editar.marca import Marca

DATOS = Path(__file__).parent / "datos" / "gemini"
CODIGO = Path(__file__).resolve().parents[1] / "fabrica"


@pytest.fixture(scope="module")
def marca():
    return Marca.cargar(RAIZ_REAL)


@pytest.fixture(scope="module")
def temporada():
    return yaml.safe_load((RAIZ_REAL / "temporada.yml").read_text(encoding="utf-8"))


def valida() -> dict:
    return json.loads((DATOS / "valida.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- recorte corto

def test_un_recorte_corto_toma_mas_fuente_hacia_delante():
    d = {"recorte": {"inicio": 2.0, "fin": 6.5}}
    nota = ojos.alargar_recorte(d, 30.0, (10.0, 30.0))
    assert d["recorte"] == {"inicio": 2.0, "fin": 12.0}          # el inicio (el gancho) no se mueve
    assert nota and "4.5 s alargado a 10.0 s" in nota


def test_al_final_de_la_fuente_se_alarga_hacia_atras():
    d = {"recorte": {"inicio": 25.0, "fin": 29.0}}
    ojos.alargar_recorte(d, 30.0, (10.0, 30.0))
    assert d["recorte"] == {"inicio": 20.0, "fin": 30.0}


def test_sin_fuente_suficiente_no_se_toca():
    d = {"recorte": {"inicio": 0.0, "fin": 6.0}}
    assert ojos.alargar_recorte(d, 8.0, (10.0, 30.0)) is None
    assert d["recorte"] == {"inicio": 0.0, "fin": 6.0}


@pytest.mark.parametrize("rec,dur", [
    ({"inicio": 3.0, "fin": 20.0}, 30.0),                          # ya está en rango
    ({"inicio": 14.0, "fin": 2.0}, 30.0),                          # invertido: lo rechaza validar_respuesta
    ({"inicio": float("nan"), "fin": 4.0}, 30.0),
    ({"inicio": 2.0, "fin": 40.0}, 30.0),                          # fuera de la fuente
    ({"inicio": 2.0, "fin": 6.0}, None),                           # sin duración medida
])
def test_lo_demas_lo_juzga_validar_respuesta(rec, dur):
    d = {"recorte": dict(rec)}
    assert ojos.alargar_recorte(d, dur, (10.0, 30.0)) is None
    assert d["recorte"] == rec or (rec["inicio"] != rec["inicio"])   # NaN no es igual a sí mismo


def test_respuesta_con_recorte_corto_pasa_tras_alargar(marca, temporada):
    d = valida()
    ini = float(d["recorte"]["inicio"])
    d["recorte"] = {"inicio": ini, "fin": ini + 4.0}
    d["lineas"] = []
    ok, motivos = ojos.validar_respuesta(json.loads(json.dumps(d)), marca, temporada, duracion=30.0)
    assert not ok and any("debe durar" in m for m in motivos)
    assert ojos.alargar_recorte(d, 30.0, None)
    assert ojos.validar_respuesta(d, marca, temporada, duracion=30.0) == (True, [])


def test_la_toma_y_el_compilado_alargan_antes_de_validar():
    for archivo in ("editar/toma.py", "formatos.py"):
        t = (CODIGO / archivo).read_text(encoding="utf-8")
        assert t.index("ojos.alargar_recorte(") < t.index("ojos.validar_respuesta("), archivo


# ---------------------------------------------------------------- rango limitado

def test_las_salidas_finales_pasan_por_salida_tv():
    assert mod_componer.SALIDA_TV == mod_historia.SALIDA_TV == "scale=out_range=tv,format=yuv420p"
    for archivo in ("editar/componer.py", "editar/historia.py"):
        t = (CODIGO / archivo).read_text(encoding="utf-8")
        assert "format=yuv420p[out]" not in t, archivo
        assert "{SALIDA_TV}[out]" in t, archivo
    for archivo in ("editar/toque.py", "editar/toma.py", "editar/compilado.py"):
        t = (CODIGO / archivo).read_text(encoding="utf-8")
        assert not re.search(r"(?<!out_range=tv,)format=yuv420p\[v", t), archivo


def _sondear(ruta: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=pix_fmt,color_range", "-of", "json", str(ruta)],
                       check=True, capture_output=True, text=True)
    return json.loads(r.stdout)["streams"][0]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="sin ffmpeg")
def test_una_fuente_de_rango_completo_sale_en_yuv420p(tmp_path):
    src = tmp_path / "completo.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x240:rate=15:duration=1", "-vf", "scale=out_range=pc,format=yuvj420p",
                    "-c:v", "libx264", "-preset", "ultrafast", str(src)], check=True)
    s = _sondear(src)
    if s.get("pix_fmt") != "yuvj420p" and s.get("color_range") != "pc":
        pytest.skip(f"este ffmpeg no generó una fuente de rango completo: {s}")
    salida = tmp_path / "salida.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-filter_complex",
                    f"[0:v]{mod_componer.SALIDA_TV}[out]", "-map", "[out]", "-c:v", "libx264", "-preset",
                    "ultrafast", "-profile:v", "high", "-pix_fmt", "yuv420p", str(salida)], check=True)
    s = _sondear(salida)
    assert s["pix_fmt"] == "yuv420p", s
    assert s.get("color_range") != "pc", s
