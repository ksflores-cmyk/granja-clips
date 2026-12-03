"""Toque de edición (Kevin, 3 dic): zoom de golpe con temblor y golpe en el pico de audio; la muestra nunca rompe."""
import subprocess

import numpy as np
import pytest

from fabrica import muestra_toque
from fabrica.editar import toque


def _video(ruta, pico=6.0, dur=10):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=1080x1920:rate=30:duration={dur}",
                    "-f", "lavfi", "-i", f"sine=f=220:d={dur}", "-filter_complex",
                    f"[1:a]volume='if(between(t,{pico},{pico + 0.4}),1,0.08)':eval=frame[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-shortest", str(ruta)], check=True)
    return ruta


def _cuadro(ruta, t):
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(ruta), "-frames:v", "1", "-f", "rawvideo",
                        "-pix_fmt", "gray", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.uint8).reshape(1920, 1080).astype(float)


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return _video(tmp_path_factory.mktemp("toque") / "toma.mp4")


def test_el_pico_es_el_grito(clip):
    assert abs(toque.pico_de_audio(clip, toque.config({})) - 6.2) < 0.2


def test_zoom_solo_durante_el_golpe(clip, tmp_path):
    sfx = tmp_path / "golpe.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=60:d=0.6", str(sfx)], check=True)
    salida = tmp_path / "out.mp4"
    d = toque.aplicar(clip, salida, toque.config({}), sfx)
    assert d["sfx"] and abs(d["pico_s"] - 6.15) < 0.2
    assert abs(toque.duracion(salida) - 10) < 0.1
    tp = d["pico_s"]
    antes, durante, despues = (np.abs(_cuadro(salida, t) - _cuadro(clip, t)).mean()
                               for t in (tp - 1.0, tp + 0.2, tp + 1.5))
    assert antes < 4 and despues < 4 and durante > 6


def test_sin_pico_no_hay_toque(tmp_path):
    silencio = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "3", "-c:v", "libx264", "-preset",
                    "ultrafast", "-c:a", "aac", str(silencio)], check=True)
    with pytest.raises(toque.ErrorToque):
        toque.aplicar(silencio, tmp_path / "o.mp4", toque.config({}))


def test_la_muestra_sube_antes_y_despues_no_listado(repo, clip, tmp_path):
    subidas = []

    class Falso:
        def subir(self, mp4, snippet, status):
            subidas.append((snippet["title"], status["privacyStatus"]))
            return f"v{len(subidas)}"

        def estado(self, vid):
            return {"status": {"privacyStatus": "unlisted"}}
    avisos = []
    r = muestra_toque.hacer(repo, {}, clip, 61, tmp_path, avisos.append, cliente=Falso())
    assert r["antes"] == "v1" and r["despues"] == "v2"
    assert [s[1] for s in subidas] == ["unlisted", "unlisted"] and "después" in subidas[1][0]
    assert any(a.startswith("::notice title=Muestra del toque::antes https://youtu.be/v1") for a in avisos)


def test_la_muestra_nunca_rompe_el_ensayo(repo, tmp_path):
    avisos = []
    assert muestra_toque.hacer(repo, {}, tmp_path / "no-existe.mp4", 1, tmp_path, avisos.append) is None
    assert any("no se pudo" in a for a in avisos)
