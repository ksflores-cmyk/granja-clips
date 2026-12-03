"""Shorts directo a YouTube (Kevin, 3 dic): libro propio, programado con publishAt, inciertos y estado real."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from fabrica import ciclo, shorts_yt
from fabrica.largo import seleccion, youtube
from fabrica.textos import Descartada

AHORA = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
CUANDO = AHORA + timedelta(hours=1)
ENV = {"YT_CLIENT_ID": "id-de-prueba-123", "YT_CLIENT_SECRET": "secreto-de-prueba", "YT_REFRESH_TOKEN": "token-1234"}
TOMA = {"numero": 61, "claves": ["clip-abc"], "id_origen": "clip-abc", "pilar": "primeras_veces",
        "gancho": "Le sale todo mal", "duracion_s": 30, "fuente_id": "t-wings667"}
TEXTOS = {"texto": "Toma 061. Le sale todo mal 😂\nCon: twitch.tv/wings667\n#GTA6 #GTAVI #Gaming",
          "titulo": "Le sale todo mal en GTA 6", "credito": "twitch.tv/wings667", "hashtags": ["#GTA6", "#GTAVI"]}


def reloj():
    return AHORA


class Respuesta(io.BytesIO):
    def __init__(self, datos):
        super().__init__(json.dumps(datos).encode())
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class ClienteFalso:
    """Imita a youtube.Cliente: token, subir (con ultima_sesion) y _pedir para las lecturas."""

    def __init__(self, vid="vid123", fallo=None, abre=True, subidas=(), estados=None, token_falla=False):
        self.vid, self.fallo, self.abre, self.subidas, self.estados = vid, fallo, abre, list(subidas), estados or {}
        self.token_falla, self.ultima_sesion, self.llamadas = token_falla, None, []

    def token(self):
        if self.token_falla:
            raise youtube.ErrorYouTube("no se pudo renovar el token (400 invalid_grant)")
        return "tok"

    def subir(self, mp4, snippet, status):
        self.llamadas.append((snippet, status))
        self.ultima_sesion = "https://sesion" if self.abre else None
        if self.fallo:
            raise self.fallo
        return self.vid

    def _pedir(self, metodo, url, *a, **k):
        if "channels" in url:
            return Respuesta({"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]})
        if "playlistItems" in url:
            return Respuesta({"items": [{"snippet": {"title": t, "resourceId": {"videoId": v}}}
                                        for t, v in self.subidas]})
        if "videos" in url:
            return Respuesta({"items": [{"id": v, "status": s} for v, s in self.estados.items()]})
        raise AssertionError(url)


@pytest.fixture
def mp4(tmp_path):
    p = tmp_path / "toma.mp4"
    p.write_bytes(b"\0" * 1000)
    return p


def _marcador(repo):
    with open(repo / "marcador.csv", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_sube_programado_con_publish_at_y_anota_el_enlace(repo, mp4):
    c = ClienteFalso()
    r = shorts_yt.programar(repo, c, TOMA, {"id": "t-wings667"}, TEXTOS, mp4, CUANDO, reloj)
    assert r == {"id": "vid123", "dueAt": "2026-12-03T16:00:00.000Z", "url": "https://youtube.com/shorts/vid123"}
    snippet, status = c.llamadas[0]
    assert status["privacyStatus"] == "private" and status["publishAt"] == "2026-12-03T16:00:00.000Z"
    assert status["selfDeclaredMadeForKids"] is False and status["containsSyntheticMedia"] is False
    assert snippet["title"] == "Le sale todo mal en GTA 6" and snippet["categoryId"] == "20"
    assert "GTA6" in snippet["tags"] and "#" not in "".join(snippet["tags"])
    e = shorts_yt.libro(repo)[0]
    assert e["estado"] == "creado" and e["video_id"] == "vid123" and e["registrado"] and e["toma"] == 61
    fila = next(f for f in _marcador(repo) if f["plataforma"] == "shorts")
    assert fila["url"] == "https://youtube.com/shorts/vid123" and "youtube:vid123" in fila["notas"]
    assert fila["hora"] == "10:00"          # 16:00 UTC = 10:00 en Guatemala


def test_no_repite_el_mismo_short(repo, mp4):
    shorts_yt.programar(repo, ClienteFalso(), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    c = ClienteFalso()
    with pytest.raises(Descartada, match="no se repite"):
        shorts_yt.programar(repo, c, TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    assert c.llamadas == []


def test_si_youtube_no_abre_la_subida_es_seguro_que_no_hay_video(repo, mp4):
    c = ClienteFalso(fallo=youtube.ErrorYouTube("POST /upload: 403 quotaExceeded"), abre=False)
    with pytest.raises(Descartada, match="no abrió"):
        shorts_yt.programar(repo, c, TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    assert shorts_yt.libro(repo)[0]["estado"] == "rechazado" and not shorts_yt.hay_pendiente(repo)
    shorts_yt.programar(repo, ClienteFalso(), TOMA, None, TEXTOS, mp4, CUANDO, reloj)     # rechazado: se puede


def test_corte_despues_de_abrir_queda_incierto_y_no_se_repite(repo, mp4):
    c = ClienteFalso(fallo=youtube.ErrorYouTube("la subida se cortó 5 veces"))
    with pytest.raises(shorts_yt.Incierto):
        shorts_yt.programar(repo, c, TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    assert shorts_yt.libro(repo)[0]["estado"] == "incierto" and shorts_yt.hay_pendiente(repo)
    assert ciclo.hay_mantenimiento(repo)
    with pytest.raises(Descartada):
        shorts_yt.programar(repo, ClienteFalso(), TOMA, None, TEXTOS, mp4, CUANDO, reloj)


def test_reconciliar_encuentra_la_subida_por_titulo(repo, mp4):
    with pytest.raises(shorts_yt.Incierto):
        shorts_yt.programar(repo, ClienteFalso(fallo=TimeoutError("lento")), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    luego = lambda: AHORA + timedelta(minutes=20)      # noqa: E731
    c = ClienteFalso(subidas=[("Otro video", "zzz"), ("Le sale todo mal en GTA 6", "vid999")])
    assert shorts_yt.reconciliar(repo, c, luego, out=lambda *_: None) == 1
    e = shorts_yt.libro(repo)[0]
    assert e["estado"] == "creado" and e["video_id"] == "vid999" and e["registrado"]
    assert any(f["url"] == "https://youtube.com/shorts/vid999" for f in _marcador(repo))


def test_reconciliar_abandona_a_las_dos_horas(repo, mp4):
    with pytest.raises(shorts_yt.Incierto):
        shorts_yt.programar(repo, ClienteFalso(fallo=TimeoutError("lento")), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    assert shorts_yt.reconciliar(repo, ClienteFalso(), lambda: AHORA + timedelta(minutes=30), out=print) == 0
    assert shorts_yt.reconciliar(repo, ClienteFalso(), lambda: AHORA + timedelta(hours=3), out=print) == 1
    assert shorts_yt.libro(repo)[0]["estado"] == "no_creado" and not shorts_yt.hay_pendiente(repo)


def test_revisar_rechazo_por_derechos_es_alerta_y_publico_se_cierra(repo, mp4):
    t2 = dict(TOMA, numero=62, claves=["clip-def"], id_origen="clip-def")
    shorts_yt.programar(repo, ClienteFalso(vid="aaa"), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    shorts_yt.programar(repo, ClienteFalso(vid="bbb"), t2, None, dict(TEXTOS, texto="Toma 062. Otro"), mp4,
                        CUANDO + timedelta(hours=3), reloj)
    c = ClienteFalso(estados={"aaa": {"uploadStatus": "rejected", "rejectionReason": "copyright"},
                              "bbb": {"uploadStatus": "processed", "privacyStatus": "public"}})
    alertas = shorts_yt.revisar(repo, c, lambda: AHORA + timedelta(days=2), out=lambda *_: None)
    assert len(alertas) == 1 and "copyright" in alertas[0] and "aaa" in alertas[0]
    por_id = {e["video_id"]: e for e in shorts_yt.libro(repo)}
    assert por_id["aaa"]["estado"] == "rechazado_yt" and por_id["bbb"]["publico"] and por_id["bbb"]["cerrado"]


def test_revisar_short_desaparecido_avisa_una_vez(repo, mp4):
    shorts_yt.programar(repo, ClienteFalso(vid="aaa"), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    luego = lambda: CUANDO + timedelta(hours=2)      # noqa: E731
    assert len(shorts_yt.revisar(repo, ClienteFalso(), luego, out=print)) == 1
    assert shorts_yt.revisar(repo, ClienteFalso(), luego, out=print) == []


def test_tope_de_youtube_directo(repo, mp4):
    for i in range(6):
        t = dict(TOMA, numero=70 + i, claves=[f"c{i}"], id_origen=f"c{i}")
        shorts_yt.programar(repo, ClienteFalso(vid=f"v{i}"), t, None, dict(TEXTOS, texto=f"Toma {70 + i}. x"),
                            mp4, CUANDO + timedelta(hours=i), reloj)
    ok, motivo = shorts_yt.admite(repo, CUANDO + timedelta(hours=6))
    assert not ok and "6 de 6" in motivo
    assert shorts_yt.admite(repo, CUANDO + timedelta(days=2))[0]


def test_activo_solo_con_secretos_via_youtube_y_sin_campana(repo):
    assert shorts_yt.activo(repo, ENV, {"id": "t-x"})
    assert not shorts_yt.activo(repo, {}, {"id": "t-x"})
    assert shorts_yt.activo(repo, ENV, None)
    campana = {"id": "cr-x", "campana": {"nombre": "Brett"}, "material": [{"url": "u", "creador": "c"}]}
    assert not shorts_yt.activo(repo, ENV, campana)         # las de campaña siguen por Buffer
    hor = repo / "config" / "horarios.yml"
    hor.write_text(hor.read_text(encoding="utf-8").replace("via: youtube", "via: buffer"), encoding="utf-8")
    assert not shorts_yt.activo(repo, ENV, {"id": "t-x"})


def test_el_ciclo_no_repite_un_clip_ya_subido_directo(repo, mp4):
    shorts_yt.programar(repo, ClienteFalso(), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    assert "clip-abc" in ciclo.claves_recientes(repo, "shorts", CUANDO + timedelta(hours=3), 24)
    assert "clip-abc" not in ciclo.claves_recientes(repo, "tiktok", CUANDO, 24)


def test_el_video_largo_no_repite_un_short_directo(repo, mp4):
    libro_buffer = [{"id": "tiktok|61|x", "toma": 61, "plataforma": "tiktok", "estado": "creado",
                     "dueAt": "2026-12-03T16:00:00.000Z",
                     "datos": {"toma": dict(TOMA, creador="twitch.tv/wings667"), "ficha_id": "t-wings667"}}]
    (repo / "estado").mkdir(exist_ok=True)
    (repo / "estado" / "buffer-envios.json").write_text(json.dumps(libro_buffer), encoding="utf-8")
    entran, fuera = seleccion.candidatas(repo)
    assert 61 in {e.numero for e in entran} or any("toma 61" in f for f in fuera)    # sin Short, la toma cuenta
    shorts_yt.programar(repo, ClienteFalso(), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    entran, fuera = seleccion.candidatas(repo)
    assert 61 not in {e.numero for e in entran} and not any("toma 61" in f for f in fuera)


def test_si_youtube_lo_deja_privado_los_shorts_vuelven_a_buffer(repo, mp4):
    shorts_yt.programar(repo, ClienteFalso(vid="aaa"), TOMA, None, TEXTOS, mp4, CUANDO, reloj)
    c = ClienteFalso(estados={"aaa": {"uploadStatus": "processed", "privacyStatus": "private"}})
    avisos = []
    assert shorts_yt.revisar(repo, c, lambda: CUANDO + timedelta(minutes=45), out=avisos.append) == []
    assert any("vuelven a Buffer" in a for a in avisos)
    assert not shorts_yt.activo(repo, ENV, {"id": "t-x"})
    (repo / shorts_yt.RUTA_BLOQUEO).unlink()
    assert shorts_yt.activo(repo, ENV, {"id": "t-x"})
