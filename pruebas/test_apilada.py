"""Apilada (Kevin, 30 nov 2026): «la cámara del streamer siempre tiene que cortarse y ponerse arriba, y el gameplay
abajo; que se vea toda la cara y todo el gameplay. Si no tiene cámara, el clip normal».

Geometría y orden de ffmpeg con funciones puras; la toma entera con el «stream» sintético de test_dividida y un
detector de caras falso (sin red ni modelos). Las pesadas van con `@pytest.mark.slow`.
"""
import copy

import numpy as np
import pytest
from PIL import Image

import test_dividida as td
from conftest import RAIZ_REAL
from fabrica import validar
from fabrica.editar import componer, dividida, estilo, historia as mod_historia, lienzo, placas
from fabrica.editar.marca import Marca


@pytest.fixture(scope="module")
def marca():
    # La apilada (fondo desenfocado) quedó como alternativa: Kevin (30 nov, 5:20) eligió la de panel 30/70
    # (pruebas de abajo, «30/70»). Estas fijan el estilo apilada.
    m = Marca.cargar(RAIZ_REAL)
    m.datos["dividida"]["estilo"] = "apilada"
    m.datos["dividida"]["sin_camara"] = "completa"      # la titulada (3 dic) se prueba abajo con marca_real
    return m


@pytest.fixture(scope="module")
def marca_real():
    m = Marca.cargar(RAIZ_REAL)
    assert m.datos["dividida"]["estilo"] == "panel" and m.datos["dividida"]["alto_facecam"] == 576
    return m


def det_1080p(fc=(1524, 300, 396, 506), cara=(1660, 420, 150, 150)):
    """Detección como la de la toma 041: facecam a la derecha de una fuente 1920x1080."""
    return {"modo": "dividida", "motivo": "prueba",
            "facecam": {"x": fc[0], "y": fc[1], "ancho": fc[2], "alto": fc[3]},
            "cara": {"x": cara[0], "y": cara[1], "ancho": cara[2], "alto": cara[3]}, "estorbos": [], "juego": None}


def dentro(a, b, tol=0):
    return (a["x"] >= b["x"] - tol and a["y"] >= b["y"] - tol and a["x"] + a["ancho"] <= b["x"] + b["ancho"] + tol
            and a["y"] + a["alto"] <= b["y"] + b["alto"] + tol)


# ---------------------------------------------------------------- geometría

def test_la_camara_va_entera_arriba_y_todo_el_juego_abajo(marca):
    geo = dividida.paneles_apilada(marca, det_1080p(), 1920, 1080, y_min=210)
    pf, pj = geo["paneles"]
    assert (pf["nombre"], pj["nombre"]) == ("facecam", "juego")
    # el juego es TODO el cuadro de la fuente, a todo el ancho, y termina sobre la franja de las apps
    assert pj["recorte"] == {"x": 0, "y": 0, "ancho": 1920, "alto": 1080, "escala": 1080 / 1920}
    assert pj["destino"] == {"x": 0, "y": 1590 - 608, "ancho": 1080, "alto": 608}
    # la cámara es la caja de la facecam entera (sin recortarla), centrada y encima del juego
    assert pf["recorte"]["x"] == 1524 and pf["recorte"]["ancho"] == 396 and pf["recorte"]["alto"] == 506
    d = pf["destino"]
    assert abs((d["x"] + d["ancho"] / 2) - 540) <= 2
    assert d["y"] + d["alto"] <= pj["destino"]["y"] - marca.datos["dividida"]["apilada"]["separacion"] + 1
    assert d["y"] >= 210
    assert dentro(geo["cara"], d)
    assert dividida.problemas_apilada(geo, marca, 1920, 1080) == []
    # la facecam que trae el juego se desenfoca dentro de su panel (la cara no se ve dos veces)
    (t,) = geo["tapar"]
    assert t["x"] + t["ancho"] <= 1080 and t["y"] + t["alto"] <= 608 and t["x"] >= 1524 * 1080 / 1920 - 2


def test_escala_uniforme_sin_deformar(marca):
    geo = dividida.paneles_apilada(marca, det_1080p(), 1920, 1080, y_min=210)
    for p in geo["paneles"]:
        r, d = p["recorte"], p["destino"]
        assert abs(r["ancho"] * r["escala"] - d["ancho"]) <= 2
        assert abs(r["alto"] * r["escala"] - d["alto"]) <= 2


def test_fuente_4_3_y_vertical(marca):
    g43 = dividida.paneles_apilada(marca, det_1080p((1000, 200, 300, 300), (1100, 280, 100, 100)), 1440, 1080,
                                   y_min=210)
    assert g43["paneles"][1]["destino"]["alto"] == 810 and g43["paneles"][1]["recorte"]["ancho"] == 1440
    # una fuente muy alta no pasa de max_alto_juego: se recorta al centro en alto, nunca en ancho
    j = dividida.juego_apilada(marca, 1080, 1920)
    assert j["destino"]["alto"] == marca.datos["dividida"]["apilada"]["max_alto_juego"]
    assert j["recorte"]["ancho"] == 1080 and j["recorte"]["y"] > 0


def test_si_la_cara_toca_el_dialogo_la_camara_se_encoge_y_la_cara_queda_libre(marca):
    det = det_1080p(cara=(1620, 700, 200, 100))          # cara pegada al borde de abajo de la facecam
    libre = dividida.paneles_apilada(marca, det, 1920, 1080, y_min=210)
    geo = dividida.paneles_apilada(marca, det, 1920, 1080, y_min=210, reserva_dialogo=150)
    assert geo["paneles"][0]["destino"]["alto"] < libre["paneles"][0]["destino"]["alto"]
    franja = {"x": 0, "y": geo["borde_dialogo"] - 150, "ancho": 1080, "alto": 150}
    assert not dividida._interseca(geo["cara"], franja, marca.datos["dividida"]["margen_cara"])


def test_si_la_cara_toca_la_cabecera_la_camara_baja(marca):
    det = det_1080p(cara=(1660, 300, 150, 150))          # cara arriba del todo de la facecam
    banda = {"x": 60, "y": 200, "ancho": 700, "alto": 180}
    geo = dividida.paneles_apilada(marca, det, 1920, 1080, y_min=210, bandas=[banda])
    assert not dividida._interseca(geo["cara"], banda, marca.datos["dividida"]["margen_cara"])


def test_cara_que_se_pasa_de_la_facecam_se_recorta_y_si_casi_no_entra_no_se_apila(marca):
    geo = dividida.paneles_apilada(marca, det_1080p(cara=(1660, 290, 150, 150)), 1920, 1080, y_min=210)
    assert geo["cara_fuente"]["y"] == 300                # el trozo de «cara» fuera de la facecam no cuenta
    with pytest.raises(ValueError, match="cara"):
        dividida.paneles_apilada(marca, det_1080p(cara=(1400, 420, 150, 150)), 1920, 1080, y_min=210)


def test_sin_sitio_para_la_camara_no_se_apila(marca):
    with pytest.raises(ValueError, match="sitio"):
        dividida.paneles_apilada(marca, det_1080p(), 1920, 1080, y_min=900)


def test_la_puerta_del_plan_ve_los_fallos_de_la_apilada(marca):
    geo = dividida.paneles_apilada(marca, det_1080p(), 1920, 1080, y_min=210)
    malo = copy.deepcopy(geo)
    malo["paneles"][1]["recorte"]["ancho"] = 1600          # juego recortado: ya no es todo el gameplay
    assert any("entero" in m for m in dividida.problemas_apilada(malo, marca, 1920, 1080))
    malo = copy.deepcopy(geo)
    malo["paneles"][0]["destino"]["y"] = 900               # cámara encima del juego
    assert any("encima" in m for m in dividida.problemas_apilada(malo, marca, 1920, 1080))
    malo = copy.deepcopy(geo)
    malo["paneles"][0]["destino"]["ancho"] += 120          # cámara deformada
    assert any("uniforme" in m for m in dividida.problemas_apilada(malo, marca, 1920, 1080))
    plan = {"geometria": {**geo, "deteccion": det_1080p(), "capas": []}}
    assert dividida.problemas_division(plan, marca) == []
    plan["geometria"]["tapar"] = []
    assert any("dos veces" in m for m in dividida.problemas_division(plan, marca))


# ---------------------------------------------------------------- ffmpeg (función pura)

def test_orden_de_ffmpeg_de_la_apilada(marca):
    geo = dividida.paneles_apilada(marca, det_1080p(), 1920, 1080, y_min=210)
    video = {"ruta": "v.mp4", "inicio": 2.0, "audio": True, "recorte": None,
             "paneles": [{"recorte": p["recorte"], "destino": p["destino"]} for p in geo["paneles"]],
             "apilada": {"fondo": geo["fondo"], "tapar": geo["tapar"]}}
    cmd = componer.orden_ffmpeg_pantalla_completa(salida="s.mp4", duracion=8.0, ancho=1080, alto=1920, video=video,
                                                  placas=[("a.png", 60, 150, 0.0, 8.0)])
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert fc.startswith("[0:v]fps=30,split=3[sb][sf][sj];")
    assert "force_original_aspect_ratio=increase,crop=270:480,boxblur=10:2,scale=1080:1920,colorchannelmixer" in fc
    assert "[sj]crop=1920:1080:0:0,scale=1080:608" in fc
    assert "[pb0]crop=" in fc and "boxblur=" in fc.split("[pb0]crop=")[1].split(";")[0]   # facecam del juego, desenfocada
    assert f"[bg][pj1]overlay=0:{1590 - 608}[b1]" in fc
    d = geo["paneles"][0]["destino"]
    assert f"[b1][pf]overlay={d['x']}:{d['y']}[c0]" in fc
    assert "[c0][1:v]overlay=60:150" in fc


def test_el_radio_del_desenfoque_nunca_pasa_de_la_mitad_del_lado():
    assert componer._radio(12, 30, 300) == 12
    assert componer._radio(50, 20, 20) == 9
    assert componer._radio(3, 200, 200) == 3


# ---------------------------------------------------------------- placas y gancho

def test_gancho_2_s_en_cortas_y_3_s_en_las_demas(marca):
    t = lienzo.Toma(**td.TOMA)
    for dur, esperado in ((10.0, 2.0), (14.5, 2.0), (14.6, 3.0), (22.0, 3.0)):
        cab = next(p for p in placas.construir(marca, t, [], dur) if p.tipo == "cabecera")
        assert cab.t1 == esperado, (dur, cab.t1)


def test_el_dialogo_de_la_apilada_apoya_en_la_costura(marca):
    t = lienzo.Toma(**td.TOMA)
    ps = placas.construir(marca, t, td.LINEAS, 8.0, None, "apilada", 972)
    for p in ps:
        if p.tipo.startswith("dialogo"):
            assert p.y + p.alto <= 972
    with pytest.raises(ValueError):
        placas.construir(marca, t, td.LINEAS, 8.0, None, "apilada")


# ---------------------------------------------------------------- detector

def test_iou_junta_cajas_casi_iguales():
    assert dividida._iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert dividida._iou((0, 0, 10, 10), (20, 20, 10, 10)) == 0.0
    assert 0.3 < dividida._iou((0, 0, 10, 10), (3, 0, 10, 10)) < 0.6


def test_el_detector_lee_los_clasificadores_de_marca_yml(marca):
    aj = dividida.ajustes_de(marca)
    assert "profileface:espejo" in aj["haar"]["clasificadores"]
    det = dividida.detector_haar(aj)
    assert det(np.zeros((360, 640), dtype=np.uint8)) == []
    malos = {**aj, "haar": {**aj["haar"], "clasificadores": ["no_existe"]}}
    with pytest.raises(dividida.SinCv2):
        dividida.detector_haar(malos)


def test_validar_exige_la_seccion_apilada(repo, editar_yaml):
    editar_yaml(repo, "marca.yml", lambda d: (d["dividida"].pop("apilada"), d["dividida"].__setitem__("estilo", "apilada"))[1])
    assert any("apilada" in e for e in validar.validar(repo).errores)


def test_validar_rechaza_un_estilo_desconocido(repo, editar_yaml):
    editar_yaml(repo, "marca.yml", lambda d: d["dividida"].__setitem__("estilo", "mosaico"))
    assert any("estilo" in e for e in validar.validar(repo).errores)


# ---------------------------------------------------------------- la toma entera

@pytest.fixture(scope="module")
def apilada(marca, tmp_path_factory):
    if not td.hay_ffmpeg:
        pytest.skip("ffmpeg no está instalado")
    tmp = tmp_path_factory.mktemp("apilada")
    stream = td.generar_stream(tmp / "stream.mp4", tmp / "gen")
    with pytest.MonkeyPatch.context() as mp:
        mp4, plan = td.componer_con(marca, stream, tmp, "apilada", td.cara_en(*td.CARA_STREAM), mp=mp)
    return {"mp4": mp4, "plan": plan, "fuente": stream, "tmp": tmp}


@td.necesita_ffmpeg
@pytest.mark.slow
def test_con_facecam_sale_apilada_y_la_puerta_en_verde(apilada, marca):
    plan = apilada["plan"]
    geo = plan["geometria"]
    assert geo["disposicion"] == "dividida" and geo["estilo"] == "apilada" and geo["posicion_placas"] == "apilada"
    info = estilo.sondear(apilada["mp4"])
    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920)
    puntos = estilo.revisar(apilada["mp4"], plan, marca)
    assert td.malos(puntos) == [], [p for p in puntos if not p[1] and "Duración de 7 a 30" not in p[0]]
    assert "[plan] Pantalla dividida (facecam arriba, juego abajo)" in [n for n, _, _ in puntos]


@td.necesita_ffmpeg
@pytest.mark.slow
def test_los_paneles_son_la_facecam_y_el_juego_de_la_fuente(apilada, marca):
    plan = apilada["plan"]
    geo = plan["geometria"]
    t = 1.5
    real = estilo._fotograma(apilada["mp4"], t)
    fuente = estilo._fotograma(apilada["fuente"], t)
    libre = estilo._mascara_placas(plan, t, marca)
    gris = lambda im: np.asarray(im.convert("L"), dtype=np.float32)
    tapado = np.zeros((marca.alto, marca.ancho), dtype=bool)
    pj = next(p for p in geo["paneles"] if p["nombre"] == "juego")
    for c in geo["tapar"]:
        y0 = pj["destino"]["y"] + c["y"]
        tapado[y0:y0 + c["alto"], c["x"]:c["x"] + c["ancho"]] = True
    for p in geo["paneles"]:
        r, d = p["recorte"], p["destino"]
        esperado = fuente.crop((r["x"], r["y"], r["x"] + r["ancho"], r["y"] + r["alto"])).resize(
            (d["ancho"], d["alto"]), Image.LANCZOS)
        zona = (slice(d["y"], d["y"] + d["alto"]), slice(d["x"], d["x"] + d["ancho"]))
        a, b = gris(real)[zona], gris(esperado)
        m = libre[zona] & ~tapado[zona]
        assert np.abs(a - b)[m].mean() < 3.0, p["nombre"]
    # dentro del juego, la facecam está desenfocada: mucho menos detalle que en la fuente
    c = geo["tapar"][0]
    y0 = pj["destino"]["y"] + c["y"]
    trozo_real = gris(real)[y0:y0 + c["alto"], c["x"]:c["x"] + c["ancho"]]
    r = pj["recorte"]
    juego = fuente.crop((r["x"], r["y"], r["x"] + r["ancho"], r["y"] + r["alto"])).resize(
        (pj["destino"]["ancho"], pj["destino"]["alto"]), Image.LANCZOS)
    trozo_fuente = gris(juego)[c["y"]:c["y"] + c["alto"], c["x"]:c["x"] + c["ancho"]]
    detalle = lambda g: float(np.abs(np.diff(g, axis=1)).mean())
    assert detalle(trozo_real) < 0.5 * detalle(trozo_fuente)


@td.necesita_ffmpeg
@pytest.mark.slow
def test_sin_facecam_el_clip_es_el_normal(marca, tmp_path):
    fondo = td.generar_stream(tmp_path / "fondo.mp4", tmp_path / "g", facecam=False, estorbos=False)
    with pytest.MonkeyPatch.context() as mp:
        _, plan = td.componer_con(marca, fondo, tmp_path, "normal", td.sin_cara, mp=mp)
    geo = plan["geometria"]
    assert geo["disposicion"] == "completa" and "recorte" in geo and "paneles" not in geo


@td.necesita_ffmpeg
@pytest.mark.slow
def test_con_facecam_la_historia_se_apaga(apilada, marca, tmp_path, monkeypatch):
    monkeypatch.setattr(dividida, "detector_haar", lambda aj: td.cara_en(*td.CARA_STREAM))
    plan = componer.componer(marca, lienzo.Toma(**td.TOMA), td.LINEAS, tmp_path / "h.mp4", duracion=td.DUR,
                             trabajo=tmp_path / "w", fuente_video=apilada["fuente"], inicio=0.0,
                             historia=mod_historia.Planificacion(plan=None, proveedor=None, motivo="sin plan"))
    assert plan["geometria"]["estilo"] == "apilada"
    assert "facecam" in plan["historia"]["motivo"]


# ---------------------------------------------------------------- regla de Kevin «camara-arriba»

def test_regla_camara_arriba_sin_facecam_y_con_facecam_cortada(marca, tmp_path):
    from fabrica.editar import reglas_kevin
    base = {"plantilla": "v2-pantalla-completa", "origen": {"archivo": "x.mp4", "inicio": 0.0}}
    sin = {**base, "geometria": {"recorte": {"x": 0, "y": 0, "ancho": 608, "alto": 1080}, "deteccion": {}}}
    assert reglas_kevin.camara_arriba(tmp_path / "v.mp4", sin, marca, None)[0]
    fc = {"x": 1500, "y": 300, "ancho": 400, "alto": 500}
    cortada = {**base, "geometria": {"recorte": {"x": 1100, "y": 0, "ancho": 608, "alto": 1080},
                                     "deteccion": {"facecam": fc}}}
    ok, det = reglas_kevin.camara_arriba(tmp_path / "v.mp4", cortada, marca, None)
    assert not ok and "cortada" in det
    fuera = {**base, "geometria": {"recorte": {"x": 600, "y": 0, "ancho": 608, "alto": 1080},
                                   "deteccion": {"facecam": fc}}}
    assert reglas_kevin.camara_arriba(tmp_path / "v.mp4", fuera, marca, None)[0]
    # con paneo: si en algún instante la ventana pasa por encima del borde de la facecam, falla
    paneo = {**base, "geometria": {"recorte": {"x": 600, "y": 0, "ancho": 608, "alto": 1080,
                                               "paneo": [[0.0, 600], [4.0, 1200]]}, "deteccion": {"facecam": fc}}}
    assert not reglas_kevin.camara_arriba(tmp_path / "v.mp4", paneo, marca, None)[0]


@td.necesita_ffmpeg
@pytest.mark.slow
def test_regla_camara_arriba_en_verde_en_la_apilada(apilada, marca):  # noqa: D103
    from fabrica.editar import reglas_kevin
    ok, det = reglas_kevin.camara_arriba(apilada["mp4"], apilada["plan"], marca, None)
    assert ok, det


# ---------------------------------------------------------------- 30/70 (Kevin, 30 nov, 5:20): lo de producción

def test_30_70_la_camara_hasta_arriba_y_el_juego_con_zoom_sin_la_facecam(marca_real):
    aj = dividida.ajustes_de(marca_real)
    assert aj["proporcion_juego"] == [1080, 1344]
    assert aj["min_alto_juego"] == 1.0                                       # Kevin, 3 dic: sólo recortado de lados
    det = det_1080p()
    # la zona del juego que da la detección: proporción 1080x1344, sin tocar la facecam
    det["juego"] = {"x": 600, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    pf, pj = geo["paneles"]
    assert (pf.get("marco") or pf["destino"]) == {"x": 0, "y": 0, "ancho": 1080, "alto": 576}   # hasta arriba, 30 %
    assert pj["destino"] == {"x": 0, "y": 576, "ancho": 1080, "alto": 1344}       # 70 %, juego con zoom
    assert pj["recorte"]["alto"] == 1080                                           # alto completo: sin zoom de más
    assert not dividida._interseca(pj["recorte"], det["facecam"])                 # sin la facecam dentro
    assert not dividida._interseca(pj["recorte"], pf["recorte"])
    assert pj["recorte"]["ancho"] < 1920                                           # los lados recortados
    assert dentro(geo["cara"], pf["destino"])
    assert dividida.problemas_paneles(geo, marca_real, 1920, 1080) == []


def test_camara_cerca_corta_arriba_y_abajo_y_la_cara_llena_el_panel(marca_real):
    # Kevin, 3 dic (toma 059): «lo más cerca posible, cortar la parte de arriba y abajo de la cámara». La caja de la
    # facecam se comió los objetos de abajo (alto 696): el recorte sale de la cara, no de esa caja.
    det = det_1080p(fc=(0, 111, 440, 696), cara=(165, 480, 138, 160))
    det["juego"] = {"x": 600, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    pf = geo["paneles"][0]
    r = pf["recorte"]
    assert pf["modo"] == "cubrir" and pf["destino"] == {"x": 0, "y": 0, "ancho": 1080, "alto": 576}
    assert r["alto"] < 0.5 * 696                                                    # corta arriba y abajo
    assert r["x"] >= 0 and r["x"] + r["ancho"] <= 440 + 2                           # de lado, dentro de la caja
    assert geo["cara"]["alto"] / 576 >= 0.45                                        # la cara grande
    assert dentro(geo["cara"], pf["destino"])
    assert dividida.problemas_paneles(geo, marca_real, 1920, 1080) == []


def test_30_70_camara_vertical_va_lo_mas_grande_posible_sin_juego_dentro(marca_real):
    # la facecam de itsmidnaa (tomas 041 y 052): vertical; llenar a lo ancho cortaría la cara: va lo más grande
    # posible con la cara entera, centrada, y los lados con ella misma desenfocada
    det = det_1080p(fc=(1524, 306, 396, 495), cara=(1668, 294, 156, 279))
    det["juego"] = {"x": 438, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    pf = geo["paneles"][0]
    assert pf["modo"] == "contener"
    r, d, m = pf["recorte"], pf["destino"], pf["marco"]
    assert r["x"] >= 1524 and r["x"] + r["ancho"] <= 1920                          # de lado, sólo la cámara
    assert r["alto"] < 495                                                          # corta arriba y abajo
    assert dentro(d, m) and d["y"] == 0 and d["alto"] == 576                        # llena el alto del panel
    assert d["ancho"] > 0.55 * 1080                                                 # más grande que la caja entera
    assert abs((d["x"] + d["ancho"] / 2) - 540) <= 2                                # centrada
    assert abs(r["ancho"] / r["alto"] - d["ancho"] / d["alto"]) < 0.02              # sin deformar
    assert dentro(geo["cara"], d, tol=1)
    assert dividida.problemas_paneles(geo, marca_real, 1920, 1080) == []


def test_30_70_camara_ancha_llena_el_panel_sin_ampliar_de_mas(marca_real):
    det = det_1080p(fc=(1280, 0, 640, 360), cara=(1520, 80, 110, 110))
    det["juego"] = {"x": 300, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    pf = geo["paneles"][0]
    assert pf["modo"] == "cubrir" and pf["destino"] == {"x": 0, "y": 0, "ancho": 1080, "alto": 576}
    assert pf["recorte"]["x"] >= 1280 - 2
    assert pf["recorte"]["escala"] <= marca_real.datos["dividida"]["panel_camara"]["max_escala"] + 1e-6
    assert dentro(geo["cara"], pf["destino"])


def test_30_70_la_puerta_ve_juego_dentro_del_panel_de_la_camara(marca_real):
    det = det_1080p(fc=(1280, 0, 640, 360), cara=(1520, 80, 110, 110))
    det["juego"] = {"x": 300, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    base = {"paneles": geo["paneles"], "cara": geo["cara"], "capas": [],
            "deteccion": {**det, "cara": geo["cara_fuente"]}}
    assert dividida.problemas_division({"geometria": base}, marca_real) == []
    ancho = [dict(p) for p in geo["paneles"]]
    ancho[0] = {**ancho[0], "recorte": {**ancho[0]["recorte"], "x": 1200, "ancho": 720}}   # se come el juego de al lado
    assert any("más ancho que la cámara" in m
               for m in dividida.problemas_division({"geometria": {**base, "paneles": ancho}}, marca_real))
    toca = [dict(p) for p in geo["paneles"]]
    toca[1] = {**toca[1], "recorte": {**toca[1]["recorte"], "x": 1052}}
    assert any("toca" in m for m in dividida.problemas_division({"geometria": {**base, "paneles": toca}}, marca_real))


def test_30_70_filtros_de_la_camara_contenida(marca_real):
    det = det_1080p(fc=(1524, 306, 396, 495), cara=(1668, 294, 156, 279))
    det["juego"] = {"x": 438, "y": 0, "ancho": 868, "alto": 1080}
    geo = dividida.paneles(marca_real, det, 1920, 1080)
    f = ";".join(componer._filtros_paneles(geo["paneles"], 1080, 1920, ""))
    d = geo["paneles"][0]["destino"]
    assert "boxblur" in f and f"overlay={d['x']}:{d['y']}" in f and "vstack" in f


def test_30_70_en_la_alterna_la_mosca_baja_con_la_fila(marca_real):
    t = lienzo.Toma(numero=41, gancho="Choque por mirar el mapa", palabra_lapiz="MAPA", lapiz="círculo",
                    escena="EXT. AUTOPISTA — DÍA", credito="Con: twitch.tv/itsmidnaa")
    ps = placas.construir(marca_real, t, [], 12.0, posicion="alterna")
    mosca = [p for p in ps if p.tipo == "mosca"]
    assert mosca and all(p.y == 596 for p in mosca)


@td.necesita_ffmpeg
@pytest.mark.slow
def test_30_70_toma_entera_con_la_puerta_en_verde(marca_real, tmp_path):
    stream = td.generar_stream(tmp_path / "stream.mp4", tmp_path / "gen")
    with pytest.MonkeyPatch.context() as mp:
        mp4, plan = td.componer_con(marca_real, stream, tmp_path, "t3070", td.cara_en(*td.CARA_STREAM), mp=mp)
    geo = plan["geometria"]
    assert geo["disposicion"] == "dividida" and "estilo" not in geo and "tapar" not in geo
    pf, pj = geo["paneles"]
    assert pf["destino"]["y"] == 0 and pf["destino"]["alto"] == 576 and pj["destino"]["alto"] == 1344
    puntos = estilo.revisar(mp4, plan, marca_real)
    assert td.malos(puntos) == [], [p for p in puntos if not p[1] and "Duración de 7 a 30" not in p[0]]
    from fabrica.editar import reglas_kevin
    ok, det = reglas_kevin.camara_arriba(mp4, plan, marca_real, None)
    assert ok, det


# ---------------------------------------------------------------- titulada (Kevin, 3 dic: sin cámara)

@td.necesita_ffmpeg
def test_titulada_el_juego_a_alto_completo_bajo_el_titulo(marca_real, tmp_path):
    assert dividida.sin_camara(marca_real) == "titulada"
    fuente = td.generar_stream(tmp_path / "f.mp4", tmp_path / "g", facecam=False, estorbos=False)
    geo = dividida.paneles_titulada(marca_real, fuente, 0.0, 3.0, 1280, 720)
    (pj,) = geo["paneles"]
    assert geo["titulo"]["alto"] == 576 and pj["destino"] == {"x": 0, "y": 576, "ancho": 1080, "alto": 1344}
    assert pj["recorte"]["alto"] == 720                                       # sólo recortado de los lados
    assert dividida.problemas_titulada({**geo, "estilo": "titulada"}, marca_real, 1280, 720) == []


def test_la_puerta_ve_una_titulada_con_zoom_de_mas(marca_real):
    geo = {"estilo": "titulada", "titulo": {"alto": 576, "color": "#F2EDE3"},
           "paneles": [{"nombre": "juego", "recorte": {"x": 400, "y": 100, "ancho": 694, "alto": 864, "escala": 1.5556},
                        "destino": {"x": 0, "y": 576, "ancho": 1080, "alto": 1344}}]}
    assert any("alto completo" in m for m in dividida.problemas_titulada(geo, marca_real, 1920, 1080))
    assert dividida.problemas_paneles(geo, marca_real, 1920, 1080)


def test_titulada_la_cabecera_es_el_titulo_todo_el_clip(marca_real):
    t = lienzo.Toma(numero=56, gancho="Ataque con escopeta y fuego", palabra_lapiz="ESCOPETA", lapiz="círculo",
                    escena="INT. CASA — DÍA", credito="Con: twitch.tv/morrito_senpai")
    ps = placas.construir(marca_real, t, [], 11.0, posicion="titulada")
    cab = next(p for p in ps if p.tipo == "cabecera")
    assert cab.t1 >= 11.0 - float(marca_real.m("cierre_s")) - 1e-6
    estandar = next(p for p in placas.construir(marca_real, t, [], 11.0) if p.tipo == "cabecera")
    assert cab.alto > estandar.alto                                            # el título, más grande
    capas = [p.capa() for p in ps]
    assert placas.problemas_capas(capas, marca_real, marca_real.datos["dividida"]["zona_accion"]) == []
    assert all(c["y"] + c["alto"] <= 576 for c in capas if c["tipo"] in ("fila", "cabecera", "mosca"))


def test_filtros_de_la_titulada_sobre_papel():
    ps = [{"nombre": "juego", "recorte": {"x": 206, "y": 0, "ancho": 868, "alto": 1080, "escala": 1.2444},
           "destino": {"x": 0, "y": 576, "ancho": 1080, "alto": 1344}}]
    f = ";".join(componer._filtros_paneles(ps, 1080, 1920, "", "#F2EDE3"))
    assert "color=c=0xF2EDE3" in f and "overlay=0:576" in f and "split" not in f
    with pytest.raises(ValueError):
        componer._filtros_paneles(ps, 1080, 1920, "")                         # un panel sin fondo: no


@td.necesita_ffmpeg
@pytest.mark.slow
def test_sin_camara_sale_titulada_con_la_puerta_en_verde(marca_real, tmp_path):
    fondo = td.generar_stream(tmp_path / "fondo.mp4", tmp_path / "g", facecam=False, estorbos=False)
    with pytest.MonkeyPatch.context() as mp:
        mp4, plan = td.componer_con(marca_real, fondo, tmp_path, "titulada", td.sin_cara, mp=mp)
    geo = plan["geometria"]
    assert geo["disposicion"] == "dividida" and geo["estilo"] == "titulada" and geo["posicion_placas"] == "titulada"
    assert td.malos(estilo.revisar(mp4, plan, marca_real)) == []
    from fabrica.editar import reglas_kevin
    ok, det = reglas_kevin.camara_arriba(mp4, plan, marca_real, None)
    assert ok, det
