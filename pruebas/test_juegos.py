"""Juegos de moda (Kevin, 3 dic 2026): GTA 6 siempre y, por datos de Twitch, los juegos que ven ahora en español."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import yaml

from fabrica import detectar, juegos, puertas

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_buscador_t as tb  # noqa: E402

MC, FN, LOL = "27471", "33214", "21779"


def st(gid, nombre, vistas, login="x"):
    return {"game_id": gid, "game_name": nombre, "viewer_count": vistas, "user_id": login, "user_login": login}


def test_medir_moda_con_bono_minimo_y_sin_categorias_que_no_son_juegos():
    cfg = {**juegos.POR_DEFECTO, "preferidos": ["Fortnite", "Minecraft"], "bono_preferidos": 1.5,
           "min_espectadores": 3000, "excluidos": ["Just Chatting", "Slots"]}
    streams = [st(FN, "Fortnite", 2500), st(MC, "Minecraft", 2100), st(MC, "Minecraft", 2000),
               st(LOL, "League of Legends", 5000), st("509658", "Just Chatting", 90000), st("1", "Slots", 9000),
               st(tb.GAME, "Grand Theft Auto VI", 99999)]
    moda = juegos.medir_moda(streams, cfg, tb.GAME)
    assert [j["nombre"] for j in moda] == ["Minecraft", "League of Legends"]       # Fortnite no llega a 3000
    assert moda[0]["puntaje"] == 4100 * 1.5


def test_hashtag_del_juego():
    assert juegos.hashtag("Grand Theft Auto V") == "#GrandTheftAutoV"
    assert juegos.hashtag("Pokémon Legends: Z-A") == "#PokemonLegendsZA"


def test_turnos_base_y_moda():
    lista = [{"id": "g", "base": True}, {"id": "m", "base": False}, {"id": "f", "base": False}]
    cfg = {**juegos.POR_DEFECTO, "turnos": ["base", 1, "base", 2]}
    assert [juegos.preferido_del_turno(lista, k, cfg) for k in range(5)] == ["g", "m", "g", "f", "g"]
    assert juegos.preferido_del_turno(lista[:1], 1, cfg) == "g"                    # sin moda: el base


def test_la_medida_se_guarda_un_dia_y_el_diagnostico_no_escribe(repo):
    llamadas = []

    def streams():
        llamadas.append(1)
        return [st(MC, "Minecraft", 9000), st(FN, "Fortnite", 4000)]
    base = {"id": tb.GAME, "nombre": "GTA 6", "hashtags": ["#GTA6"]}
    sin = juegos.juegos_de_hoy(repo, tb.AHORA, base, streams, escribir=False)
    assert [j["nombre"] for j in sin] == ["GTA 6", "Minecraft", "Fortnite"]
    assert not (repo / "estado" / "juegos-moda.json").exists()
    lista = juegos.juegos_de_hoy(repo, tb.AHORA, base, streams)
    assert lista[1]["hashtags"] == ["#Minecraft", "#Gaming", "#Clips"] and lista[0]["base"]
    juegos.juegos_de_hoy(repo, tb.AHORA + timedelta(hours=2), base, streams)
    assert len(llamadas) == 2                                                     # la guardada sirve el mismo día
    assert juegos.ids_de_moda(repo, tb.AHORA) == {MC, FN}


def test_si_la_medida_falla_sale_solo_gta(repo):
    def falla():
        raise detectar.ErrorTwitch("caído")
    base = {"id": tb.GAME, "nombre": "GTA 6", "hashtags": []}
    assert [j["nombre"] for j in juegos.juegos_de_hoy(repo, tb.AHORA, base, falla)] == ["GTA 6"]


def test_apagado_no_mide(repo, editar_yaml):
    editar_yaml(repo, "config/juegos.yml", lambda d: d.update(activo=False))
    base = {"id": tb.GAME, "nombre": "GTA 6", "hashtags": []}
    assert juegos.juegos_de_hoy(repo, tb.AHORA, base, lambda: 1 / 0) == [{**base, "base": True}]
    assert juegos.ids_de_moda(repo, tb.AHORA) == set()


def test_la_puerta_del_juego_acepta_los_de_moda():
    c = tb.detectar.Candidato(fuente_id="t-ana", origen="twitch", id_origen="c9", url="u", titulo="t",
                              creador="ana", idioma="es", juego_id=MC, duracion_s=20.0, vistas=10,
                              vistas_por_hora=1.0, creado_en=None, vod_offset=None)
    assert puertas.puerta_juego(c, tb.GAME, None, {MC})[0]
    ok, motivo = puertas.puerta_juego(c, tb.GAME, None, set())
    assert not ok and "de moda" in motivo


def test_el_buscador_trae_gta_y_el_juego_de_moda_con_su_ficha(repo):
    clips = [tb.clip("c1", "1", "Ana", 300), tb.clip("m1", "2", "Beto", 900, game=MC),
             tb.clip("m2", "3", "Caro", 50, game=MC)]
    t = tb.Twitch(clips=clips, users={"1": "ana", "2": "beto", "3": "caro"},
                  followers={"1": 5000, "2": 50000, "3": 2000},
                  streams=[st(MC, "Minecraft", 8000, "2"), st(LOL, "League of Legends", 1000, "9")])
    cands, saltos, fichas = tb.correr_t(repo, t)
    # 1.ª toma del día: turno de GTA; el juego de moda no se busca (3 dic: buscar todos tardó 663 s)
    assert {c.id_origen for c in cands} == {"c1"}
    assert any("juegos de hoy: GTA 6, Minecraft" in s for s in saltos)
    assert any("se buscan en esta corrida: GTA 6" == s.split("ficha T: ")[-1] for s in saltos)
    guardado = json.loads((repo / "estado" / "juegos-moda.json").read_text(encoding="utf-8"))
    assert [j["nombre"] for j in guardado["juegos"]] == ["Minecraft"]           # LoL no llega al mínimo
    hoy = tb.AHORA.astimezone(juegos.ZONA).date().isoformat()
    (repo / "estado" / "recetas.jsonl").write_text(json.dumps({"fecha": hoy, "numero": 1}) + "\n", encoding="utf-8")
    cands, saltos, fichas = tb.correr_t(repo, t)                                # 2.ª: turno del de moda
    por_ficha = {f["id"]: f for f in fichas}
    juego_de = {c.id_origen: por_ficha[c.fuente_id]["juego"] for c in cands}
    assert juego_de == {"c1": "GTA 6", "m1": "Minecraft", "m2": "Minecraft"}
    assert por_ficha["t-beto"]["reglas"]["etiquetas_obligatorias"] == ["#Minecraft", "#Gaming", "#Clips"]


def test_el_turno_pone_primero_el_juego_que_toca(repo):
    (repo / "estado").mkdir(exist_ok=True)
    (repo / "estado" / "juegos-moda.json").write_text(json.dumps(
        {"medida": tb.AHORA.isoformat(), "juegos": [{"id": MC, "nombre": "Minecraft"}]}), encoding="utf-8")
    hoy = tb.AHORA.astimezone(juegos.ZONA).date().isoformat()

    def cand(cid, gid):
        return tb.detectar.Candidato(fuente_id="f", origen="twitch", id_origen=cid, url="u", titulo="t", creador="c",
                                     idioma="es", juego_id=gid, duracion_s=20.0, vistas=1, vistas_por_hora=1.0,
                                     creado_en=None, vod_offset=None)
    orden = [cand("g1", tb.GAME), cand("m1", MC), cand("g2", tb.GAME)]
    assert [c.id_origen for c in juegos.por_turno(orden, repo, tb.AHORA)] == ["g1", "g2", "m1"]   # 1.ª del día: GTA
    (repo / "estado" / "recetas.jsonl").write_text(json.dumps({"fecha": hoy, "numero": 1}) + "\n", encoding="utf-8")
    assert [c.id_origen for c in juegos.por_turno(orden, repo, tb.AHORA)] == ["m1", "g1", "g2"]   # 2.ª: la de moda


def test_config_de_juegos_de_kevin():
    cfg = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "juegos.yml").read_text(encoding="utf-8"))
    assert cfg["activo"] is True and cfg["preferidos"] == ["Fortnite", "Minecraft"]
    assert "Just Chatting" in cfg["excluidos"] and "Slots" in cfg["excluidos"]


def test_el_juego_extra_tiene_tope_de_segundos(repo):
    (repo / "config" / "juegos.yml").write_text((repo / "config" / "juegos.yml").read_text(encoding="utf-8")
                                                .replace("presupuesto_extra_s: 120", "presupuesto_extra_s: 0"),
                                                encoding="utf-8")
    hoy = tb.AHORA.astimezone(juegos.ZONA).date().isoformat()
    (repo / "estado").mkdir(exist_ok=True)
    (repo / "estado" / "recetas.jsonl").write_text(json.dumps({"fecha": hoy, "numero": 1}) + "\n", encoding="utf-8")
    clips = [tb.clip("c1", "1", "Ana", 300), tb.clip("m1", "2", "Beto", 900, game=MC)]
    t = tb.Twitch(clips=clips, users={"1": "ana", "2": "beto"}, followers={"1": 5000, "2": 50000},
                  streams=[st(MC, "Minecraft", 8000, "2")])
    cands, saltos, fichas = tb.correr_t(repo, t)
    assert {c.id_origen for c in cands} == {"c1"}                  # sin segundos, el extra no consulta streamers
