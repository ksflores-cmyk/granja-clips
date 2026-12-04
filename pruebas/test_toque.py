"""Toque de edición (Kevin, 3 dic): zoom de golpe con temblor y un meme (o el golpe CC0) en el pico; sin música.
Sobre la toma aprobada; si algo falla o la puerta técnica no pasa, la toma queda como estaba."""
import io
import json
import subprocess
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from fabrica.editar import memes_toque, toque
from fabrica.largo import memes
from test_n4 import carpetas, video20  # noqa: F401

AHORA = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)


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


def _wav(ruta, f=900, d=0.8):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={f}:d={d}", "-ar", "48000",
                    str(ruta)], check=True)
    return ruta


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    return _video(tmp_path_factory.mktemp("toque") / "toma.mp4")


def test_el_pico_es_el_grito(clip):
    assert abs(toque.pico_de_audio(clip, toque.config({})) - 6.2) < 0.2


def test_zoom_solo_durante_el_golpe_y_sin_musica(clip, tmp_path):
    salida = tmp_path / "out.mp4"
    d = toque.aplicar(clip, salida, toque.config({}), _wav(tmp_path / "e.wav"), -3)
    assert d["efecto"] and abs(d["pico_s"] - 6.15) < 0.2
    assert abs(toque.duracion(salida) - 10) < 0.1
    tp = d["pico_s"]
    antes, durante, despues = (np.abs(_cuadro(salida, t) - _cuadro(clip, t)).mean()
                               for t in (tp - 1.0, tp + 0.2, tp + 1.5))
    assert antes < 4 and despues < 4 and durante > 6
    assert "musica" not in toque.POR_DEFECTO and "musica_baja" not in toque.POR_DEFECTO


def test_sin_pico_no_hay_toque(tmp_path):
    silencio = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=3",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "3", "-c:v", "libx264", "-preset",
                    "ultrafast", "-c:a", "aac", str(silencio)], check=True)
    with pytest.raises(toque.ErrorToque):
        toque.aplicar(silencio, tmp_path / "o.mp4", toque.config({}))


def _marca(**t):
    return {"toque": {"activo": True, "memes": True, "memes_fijos": [], **t}}


def test_a_la_toma_con_meme(repo, clip, tmp_path, monkeypatch):
    mp4 = tmp_path / "toma.mp4"
    mp4.write_bytes(clip.read_bytes())
    meme = memes.Meme(nombre="Original fah", mp3="https://x/fah.mp3", pagina="https://x/fah", categoria="fail")
    efecto = _wav(tmp_path / "fah.wav")
    monkeypatch.setattr(memes_toque, "biblioteca", lambda *a, **k: [meme])
    monkeypatch.setattr(memes_toque, "elegir", lambda *a, **k: meme)
    monkeypatch.setattr(memes_toque, "preparar", lambda *a, **k: str(efecto))
    antes = mp4.read_bytes()
    info = toque.a_la_toma(repo, mp4, "Se cae del techo", _marca(), {"GEMINI_API_KEY": "k"}, tmp_path,
                           revisar=lambda r: [])
    assert info["aplicado"] and info["efecto"] == "meme: Original fah" and mp4.read_bytes() != antes
    assert json.loads((repo / memes_toque.RUTA).read_text(encoding="utf-8"))["usados"] == ["Original fah"]


def test_si_la_puerta_tecnica_no_pasa_la_toma_queda_sin_toque(repo, clip, tmp_path, monkeypatch):
    mp4 = tmp_path / "toma.mp4"
    mp4.write_bytes(clip.read_bytes())
    monkeypatch.setattr(memes_toque, "biblioteca", lambda *a, **k: [])
    antes = mp4.read_bytes()
    info = toque.a_la_toma(repo, mp4, "x", _marca(), {}, tmp_path, revisar=lambda r: ["Sin recortes de audio"])
    assert not info["aplicado"] and "puerta técnica" in info["motivo"] and mp4.read_bytes() == antes
    assert not list(tmp_path.glob("*-toque.mp4"))


def test_el_toque_nunca_tumba_la_toma(repo, tmp_path):
    mp4 = tmp_path / "rota.mp4"
    mp4.write_bytes(b"no es video")
    info = toque.a_la_toma(repo, mp4, "x", _marca(memes=False), {}, tmp_path, revisar=lambda r: [])
    assert not info["aplicado"] and info["motivo"] and mp4.read_bytes() == b"no es video"


# ---------------------------------------------------------------- biblioteca de memes del toque

PAGINA = """<div class="instant"><button class="small-button" onclick="play('/media/sounds/{a}.mp3', 'l1', 'x')"></button>
<a href="/es/instant/{a}-1/" class="instant-link link-secondary">{n}</a></div>"""


class Web:
    def __init__(self, paginas):
        self.paginas, self.pedidas = paginas, []

    def __call__(self, req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else req
        self.pedidas.append(url)
        for clave, html in self.paginas.items():
            if clave in url:
                return io.BytesIO(html.encode())
        raise OSError(f"sin página para {url}")


def test_la_biblioteca_suma_el_fijo_y_se_guarda_sin_audio(repo, monkeypatch):
    web = Web({"search/?name=fahh": PAGINA.format(a="original-fah", n="Original fah"),
               "/index/": PAGINA.format(a="nuevo", n="Meme nuevo")})
    monkeypatch.setattr(memes, "filtrar", lambda cand, *a, **k: [m for m in cand])
    cfg = toque.config(_marca(memes_fijos=[{"buscar": "fahh", "categoria": "fail"}]))
    lib = memes_toque.biblioteca(repo, "k", AHORA, cfg, salida=lambda *_: None, abrir=web)
    assert [m.nombre for m in lib] == ["Original fah", "Meme nuevo"] and lib[0].categoria == "fail"
    guardado = json.loads((repo / memes_toque.RUTA).read_text(encoding="utf-8"))
    assert all("ruta" not in m and "duracion" not in m for m in guardado["memes"])
    web.pedidas.clear()                                          # la semana guardada no vuelve a la red
    assert [m.nombre for m in memes_toque.biblioteca(repo, "k", AHORA + timedelta(days=2), cfg, abrir=web)] == \
        ["Original fah", "Meme nuevo"] and web.pedidas == []


def test_la_biblioteca_quita_los_excluidos(repo, monkeypatch):
    lista = [memes.Meme(nombre="Vine Boom", mp3="a"), memes.Meme(nombre="Fahhh", mp3="b")]
    assert [m.nombre for m in memes_toque.sin_excluidos(lista, ["vine boom"])] == ["Fahhh"]


def test_elegir_no_repite_los_ultimos(repo, monkeypatch):
    lib = [memes.Meme(nombre=n, mp3=n) for n in ("A", "B", "C")]
    (repo / "estado").mkdir(exist_ok=True)
    (repo / memes_toque.RUTA).write_text(json.dumps({"usados": ["A", "B"]}), encoding="utf-8")
    vistas = []

    def asignar(clips, opciones, *a, **k):
        vistas.append([m.nombre for m in opciones])
        return {0: opciones[0]}
    monkeypatch.setattr(memes, "asignar", asignar)
    m = memes_toque.elegir(repo, "texto", lib, "k", toque.config(_marca(memes_no_repetir=3)), salida=print)
    assert m.nombre == "C" and vistas == [["C"]]
    assert memes_toque.elegir(repo, "texto", lib, "", toque.config(_marca()), salida=print) is None   # sin Gemini


@pytest.mark.slow
def test_hacer_toma_con_el_toque_encendido(repo, tmp_path, video20, carpetas, monkeypatch):
    # De punta a punta: la toma aprobada recibe el toque (aquí con el golpe de respaldo, sin red) y el plan lo anota.
    from test_n4 import correr
    from fabrica.editar import sfx as mod_sfx
    marca = repo / "marca.yml"
    marca.write_text(marca.read_text(encoding="utf-8").replace("toque:", "toque:", 1)
                     .replace("  activo: false", "  activo: true", 1), encoding="utf-8")
    golpe = _wav(tmp_path / "golpe.wav", f=80, d=0.5)
    monkeypatch.setattr(memes_toque, "biblioteca", lambda *a, **k: [])
    monkeypatch.setattr(mod_sfx, "de_tipo", lambda raiz, tipo: {"ruta": str(golpe), "id": "golpe"})
    r = correr(repo, "valida", tmp_path, video20)
    assert r.ok, r.motivos
    t = r.plan["toque"]
    assert t["aplicado"], t
    assert json.loads(r.mp4.with_suffix(".plan.json").read_text(encoding="utf-8"))["toque"] == t


def test_sin_el_filtro_de_gemini_la_semana_no_se_guarda(repo, monkeypatch):
    # 4 dic: con 429 la biblioteca quedó sólo con el fijo; guardarla así dejaba la semana entera con un meme
    web = Web({"search/?name=fahh": PAGINA.format(a="original-fah", n="Original fah"),
               "/index/": PAGINA.format(a="nuevo", n="Meme nuevo")})
    monkeypatch.setattr(memes, "filtrar", lambda cand, *a, **k: [])
    cfg = toque.config(_marca(memes_fijos=[{"buscar": "fahh", "categoria": "fail"}]))
    lib = memes_toque.biblioteca(repo, "k", AHORA, cfg, salida=lambda *_: None, abrir=web)
    assert [m.nombre for m in lib] == ["Original fah"] and not (repo / memes_toque.RUTA).exists()


def test_gemini_429_se_reintenta_una_vez(monkeypatch):
    import urllib.error
    monkeypatch.setattr(memes, "ESPERA_429", 0.01)
    llamadas = []

    def abrir(req, timeout=90):
        llamadas.append(req.full_url)
        if len(llamadas) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "cupo", {}, None)
        cuerpo = {"candidates": [{"content": {"parts": [{"text": json.dumps({"ok": 1})}]}}]}
        return io.BytesIO(json.dumps(cuerpo).encode())
    assert memes.gemini_json("x", "k", ["m1", "m2"], abrir, salida=lambda *_: None) == {"ok": 1}
    assert len(llamadas) == 2 and all("m1" in u for u in llamadas)
