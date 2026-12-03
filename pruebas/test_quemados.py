"""Subtítulos quemados del streamer: Gemini, la segunda red de píxeles y (desde el 3 dic) el descarte sin tapar."""
import shutil
import subprocess

import numpy as np
import pytest

from fabrica import ojos
from fabrica.editar import toma


def test_franja_fiable():
    assert ojos.franja_quemados({"subtitulos_quemados": True, "subtitulos_franja": [0.78, 0.92]}) == (0.78, 0.92)


@pytest.mark.parametrize("fr", [None, [0.8], [0.9, 0.8], [0.1, 0.5], [0.5, 0.505], [-0.1, 0.1], [0.9, 1.2], ["a", 1]])
def test_franja_no_fiable(fr):
    d = {"subtitulos_quemados": True}
    if fr is not None:
        d["subtitulos_franja"] = fr
    assert ojos.franja_quemados(d) is None
    assert "subtítulos quemados" in toma.motivo_quemados(d)


def test_sin_quemados_no_hay_franja_ni_motivo():
    d = {"subtitulos_quemados": False, "subtitulos_franja": [0.8, 0.9]}
    assert ojos.franja_quemados(d) is None and toma.motivo_quemados(d) is None


def test_orden_tapar_es_pura_y_difumina_a_lo_ancho():
    o = toma.orden_tapar("f.mp4", 3.5, 12.0, (0.8, 0.9), "d.mp4")
    g = o[o.index("-filter_complex") + 1]
    assert o[o.index("-ss") + 1] == "3.5" and o[o.index("-t") + 1] == "12"
    assert "crop=iw:" in g and "boxblur" in g and "overlay=0:" in g
    assert "-map" in o and "0:a?" in o and o[-1] == "d.mp4"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="sin ffmpeg")
def test_tapar_franja_con_ffmpeg(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=3", "-f", "lavfi",
                    "-i", "sine=d=3", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
    out = toma.tapar_franja(src, 0.5, 2.0, (0.7, 0.9), tmp_path / "t.mp4")
    sal = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                                   "-of", "csv=p=0", str(out)], text=True)
    assert "video,640,360" in sal and "audio" in sal


def test_validar_respuesta_rechaza_franja_mal_formada():
    from fabrica.editar.marca import Marca
    ok, motivos = ojos.validar_respuesta({"subtitulos_franja": "abajo"}, Marca.cargar(), {})
    assert any("subtitulos_franja" in m for m in motivos)


def test_kevin_3_dic_con_quemados_se_descarta_aunque_haya_franja():
    # antes se tapaba la franja; Kevin, 3 dic: «no pueden salir clips así», ni tapados ni recortados
    d = {"subtitulos_quemados": True, "subtitulos_franja": [0.78, 0.92]}
    assert ojos.franja_quemados(d) == (0.78, 0.92)
    assert "no sale" in toma.motivo_quemados(d)


def _cuadro(caja=None, texto_ancho=0.6, logo=False):
    """Cuadro 640x360 de «juego» con ruido; `caja`: (x, y, w, h) de una caja morada con letras blancas."""
    rng = np.random.default_rng(1)
    g = rng.integers(30, 120, size=(360, 640, 1)).astype(np.uint8)       # juego oscuro, poco saturado
    f = np.repeat(g, 3, axis=2).copy()
    if caja:
        x, y, w, h = caja
        f[y:y + h, x:x + w] = (120, 40, 200)
        tw = int(w * texto_ancho)
        for k in range(x + 6, x + 6 + tw, 7):            # «letras»: trazos blancos
            f[y + 5:y + h - 5, k:k + 3] = (250, 250, 250)
    return f


def _cfg():
    from fabrica.editar.marca import Marca
    return Marca.cargar().datos["quemados"]


def test_la_red_de_pixeles_ve_subtitulos_palabra_por_palabra():
    from fabrica.editar import quemados
    fotos = [_cuadro((260, 300, 60 + 20 * i, 26)) if i % 2 == 0 else _cuadro() for i in range(10)]
    hay, det = quemados.revisar(fotos, _cfg())
    assert hay, det


def test_un_logo_fijo_del_stream_no_cuenta():
    from fabrica.editar import quemados
    fotos = [_cuadro((40, 310, 130, 26)) for _ in range(10)]          # «Capturado con …»: misma caja siempre
    hay, det = quemados.revisar(fotos, _cfg())
    assert not hay, det


def test_sin_caja_ni_texto_no_hay_quemados():
    from fabrica.editar import quemados
    assert quemados.revisar([_cuadro() for _ in range(10)], _cfg())[0] is False


def test_la_caja_arriba_no_cuenta():
    from fabrica.editar import quemados
    fotos = [_cuadro((260, 20, 60 + 20 * i, 26)) for i in range(10)]
    assert quemados.revisar(fotos, _cfg())[0] is False
