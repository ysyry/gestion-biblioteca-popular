"""Envíos a socios: a quién le llega ("Para") y por qué.

La pantalla muestra, socio por socio, por qué le llega o no un envío. Esa explicación
y el envío de verdad salen de la misma clasificación (`auto_mail._clasificar`): estos
tests fijan las reglas para que no se separen.
"""
import pytest

from app import auto_mail, cache, mail

#  1 Ana   — un libro al día que vence en 15 días · no debe
#  2 Beto  — un libro vencido hace 5 días · debe 2 meses
#  3 Caro  — sin libros · no debe · con email
#  4 Dani  — de baja (B) · libro vencido
#  5 Eva   — becada: debe 4 meses en la planilla, pero no cuenta
#  6 Fede  — debe 1 mes · email "No tiene"
LOANS = [
    {"cardnumber": "1", "firstname": "Ana", "surname": "A", "email": "ana@x.com", "title": "Rayuela",
     "date_due": "2026-12-11", "dias_atraso": "-15"},
    {"cardnumber": "2", "firstname": "Beto", "surname": "B", "email": "beto@x.com", "title": "Ficciones",
     "date_due": "2026-11-21", "dias_atraso": "5"},
    {"cardnumber": "4", "firstname": "Dani", "surname": "D", "email": "dani@x.com", "title": "El Aleph",
     "date_due": "2026-11-01", "dias_atraso": "25"},
]
MEMBERS = {
    "1": {"cardnumber": "1", "firstname": "Ana", "surname": "A", "email": "ana@x.com", "categorycode": "AD"},
    "2": {"cardnumber": "2", "firstname": "Beto", "surname": "B", "email": "beto@x.com", "categorycode": "AD"},
    "3": {"cardnumber": "3", "firstname": "Caro", "surname": "C", "email": "caro@x.com", "categorycode": "AD"},
    "4": {"cardnumber": "4", "firstname": "Dani", "surname": "D", "email": "dani@x.com", "categorycode": "B"},
    "5": {"cardnumber": "5", "firstname": "Eva", "surname": "E", "email": "eva@x.com", "categorycode": "BEC."},
    "6": {"cardnumber": "6", "firstname": "Fede", "surname": "F", "email": "No tiene", "categorycode": "AD"},
}
CUOTAS = {"2": {"matricula": "2", "debe": 2, "impagos": ["Oct", "Nov"]},
          "5": {"matricula": "5", "debe": 4, "impagos": []},
          "6": {"matricula": "6", "debe": 1, "impagos": ["Nov"]}}


@pytest.fixture(autouse=True)
def koha(monkeypatch):
    async def loans():
        return [dict(x) for x in LOANS]

    async def members():
        return {k: dict(v) for k, v in MEMBERS.items()}

    async def cmap():
        return {k: dict(v) for k, v in CUOTAS.items()}

    monkeypatch.setattr(auto_mail, "_all_loans", loans)
    monkeypatch.setattr(auto_mail, "_members_map", members)
    monkeypatch.setattr(auto_mail, "_cuota_map", cmap)
    monkeypatch.setattr(auto_mail.cuotas, "configured", lambda: True)
    cache.invalidate("auto_socios_datos")
    yield
    cache.invalidate("auto_socios_datos")


def _rep(**kw):
    base = {"tipo": "socios", "subject": "Hola {{nombre}}", "body": "{{prestamos}}", "footer": "",
            "para_todos": False, "incluir_por_vencer": False, "incluir_vencidos": False,
            "incluir_cuotas": False, "umbral_atraso": 1, "umbral_cuota": 1, "dias_antes": 0, "excluidos": []}
    return {**base, **kw}


async def _a_quienes(**kw):
    return sorted(r["_carnet"] for r in (await auto_mail._socios_recipients(_rep(**kw)))["recipients"])


async def test_todos_los_socios_menos_las_bajas():
    # Le llega también a quien no tiene libros ni deuda (Caro); a la baja (Dani), no.
    assert await _a_quienes(para_todos=True) == ["1", "2", "3", "5", "6"]


async def test_libros_al_dia_son_todos_los_no_vencidos_sin_importar_cuando_vencen():
    # Ana vence en 15 días y "dias_antes" es 0: antes quedaba afuera. Ahora entra.
    assert await _a_quienes(incluir_por_vencer=True) == ["1"]


async def test_vencidos_respeta_desde_cuantos_dias():
    assert await _a_quienes(incluir_vencidos=True, umbral_atraso=5) == ["2"]
    assert await _a_quienes(incluir_vencidos=True, umbral_atraso=6) == []


async def test_deben_cuota_sin_becados_y_desde_cuantos_meses():
    assert await _a_quienes(incluir_cuotas=True) == ["2", "6"]
    assert await _a_quienes(incluir_cuotas=True, umbral_cuota=2) == ["2"]


async def test_varios_grupos_suman_sin_repetir():
    assert await _a_quienes(incluir_por_vencer=True, incluir_vencidos=True, incluir_cuotas=True) == ["1", "2", "6"]


async def test_sin_grupos_no_le_llega_a_nadie():
    assert await _a_quienes() == []


async def test_lo_que_se_escribe_no_cambia_a_quien_le_llega():
    assert await _a_quienes(incluir_vencidos=True, body="{{prestamos}} {{activos}} {{meses_debe}}") == ["2"]


async def test_los_excluidos_no_reciben():
    assert await _a_quienes(para_todos=True, excluidos=["3", "1"]) == ["2", "5", "6"]


async def test_activos_lista_todos_los_libros_al_dia():
    recs = (await auto_mail._socios_recipients(_rep(incluir_por_vencer=True)))["recipients"]
    assert recs[0]["vars"]["activos"] == "• Rayuela (vence 11/12/2026)"
    assert recs[0]["vars"]["cantidad_activos"] == "1"


async def test_audiencia_cuenta_y_explica():
    a = await auto_mail.audiencia(_rep(incluir_vencidos=True, incluir_cuotas=True, excluidos=[]))
    por = {s["carnet"]: s for s in a["socios"]}
    assert "4" not in por                                    # la baja ni aparece
    assert por["2"]["motivos"] == ["vencidos", "cuota"] and por["2"]["recibe"]
    assert por["6"]["motivos"] == ["cuota"] and not por["6"]["recibe"]   # email "No tiene"
    assert por["6"]["email"] == "" and por["6"]["email_cargado"] == "No tiene"
    assert por["1"]["motivos"] == [] and por["1"]["al_dia"] == 1        # tiene libros al día, pero no está en Para
    assert por["5"]["debe"] == 0                             # becada: la deuda no cuenta
    assert a["recibe"] == 1 and a["sin_email"] == 1 and a["excluidos"] == 0
    assert a["con_email"] == 4                               # Ana, Beto, Caro, Eva
    assert a["grupos"] == {"todos": 4, "al_dia": 1, "pronto": 0, "vencidos": 1, "cuota": 1, "elegido": 0}
    assert a["cuota_disponible"] is True


async def test_audiencia_coincide_con_el_envio():
    rep = _rep(para_todos=True, excluidos=["3"])
    a = await auto_mail.audiencia(rep)
    recs = (await auto_mail._socios_recipients(rep))["recipients"]
    assert sorted(s["carnet"] for s in a["socios"] if s["recibe"]) == sorted(r["_carnet"] for r in recs if r["email"])


async def test_audiencia_sigue_si_la_planilla_falla(monkeypatch):
    async def rota():
        raise RuntimeError("Sheets no responde")
    monkeypatch.setattr(auto_mail, "_cuota_map", rota)
    a = await auto_mail.audiencia(_rep(incluir_por_vencer=True))
    assert a["cuota_disponible"] is False and a["recibe"] == 1


async def test_el_envio_que_usa_la_cuota_no_sale_si_la_planilla_falla(monkeypatch):
    async def rota():
        raise RuntimeError("Sheets no responde")
    monkeypatch.setattr(auto_mail, "_cuota_map", rota)
    with pytest.raises(RuntimeError):
        await auto_mail._socios_recipients(_rep(incluir_cuotas=True))


async def test_vista_previa_de_un_socio_puntual_aunque_hoy_no_le_toque():
    d = await auto_mail.build_socios(_rep(incluir_vencidos=True), carnet="1")
    s = d["sample"]
    assert s["carnet"] == "1" and s["motivos"] == []
    assert "Rayuela" in s["body"] and "Rayuela" in s["html"]
    assert s["subject"] == "Hola Ana"
    assert d["total"] == 1                                   # la lista sigue siendo la de verdad (Beto)


def test_email_valido():
    assert mail.email_valido("ana@x.com") == "ana@x.com"
    assert mail.email_valido("  ana@x.com ") == "ana@x.com"
    assert mail.email_valido("a@x.com b@y.com.ar") == "a@x.com"
    assert mail.email_valido("a@x.com;b@y.com") == "a@x.com"
    assert mail.email_valido("No tiene") is None
    assert mail.email_valido("") is None and mail.email_valido(None) is None
    assert mail.email_valido("sin arroba.com") is None


async def test_send_campaign_salta_los_emails_que_no_sirven():
    res = await mail.send_campaign("S", "B", [{"email": "No tiene", "vars": {}},
                                              {"email": "a@x.com b@y.com", "vars": {}}], dry_run=True)
    st = [(r["status"], r["email"]) for r in res["resultados"]]
    assert st[0][0] == "skipped" and "no válido" in res["resultados"][0]["detail"]
    assert st[1] == ("simulado", "a@x.com")


# ── Socios elegidos a mano (lo que antes era "Escribir") ─────────────────────
async def test_elegidos_a_mano_se_suman_a_los_grupos():
    assert await _a_quienes(elegidos=["3"]) == ["3"]                       # Caro: sin libros ni deuda
    assert await _a_quienes(elegidos=["03", "1"], incluir_vencidos=True) == ["1", "2", "3"]
    assert await _a_quienes(elegidos=["4"]) == []                          # de baja: igual no
    assert await _a_quienes(elegidos=["3"], excluidos=["3"]) == []


async def test_audiencia_explica_al_elegido():
    a = await auto_mail.audiencia(_rep(elegidos=["3"]))
    caro = next(s for s in a["socios"] if s["carnet"] == "3")
    assert caro["motivos"] == ["elegido"] and caro["recibe"]
    assert a["grupos"]["elegido"] == 1


def test_un_envio_nuevo_a_socios_arranca_sin_grupos(store):
    r = auto_mail.add_report("socios", "Aviso", modo="una_vez", elegidos=["100"])
    assert r["modo"] == "una_vez" and r["enabled"] is False
    assert r["elegidos"] == ["100"]
    assert not (r["para_todos"] or r["incluir_por_vencer"] or r["incluir_vencidos"] or r["incluir_cuotas"])
    assert auto_mail.add_report("socios", "Otro")["modo"] == "repetido"


async def test_un_envio_una_vez_nunca_sale_solo(store, monkeypatch):
    r = auto_mail.add_report("socios", "Aviso", modo="una_vez")
    auto_mail.update_report(r["id"], {"enabled": True})
    corridos = []

    async def run(rep, **kw):
        corridos.append(rep["id"])
    monkeypatch.setattr(auto_mail, "run_report", run)
    await auto_mail.tick()
    assert r["id"] not in corridos


async def test_mensaje_personalizado_para_un_socio():
    rep = _rep(elegidos=["1", "2"], subject="Hola {{nombre}}", body="Común",
               personalizados={"01": {"subject": "", "body": "Solo para {{nombre}}"}})
    recs = {r["_carnet"]: r for r in (await auto_mail._socios_recipients(rep))["recipients"]}
    assert recs["1"]["body"] == "Solo para {{nombre}}" and recs["1"]["subject"] is None
    assert recs["2"]["body"] is None
    d = await auto_mail.build_socios(rep, carnet="1")
    assert d["sample"]["body"] == "Solo para Ana" and d["sample"]["personalizado"]
    a = await auto_mail.audiencia(rep)
    assert {s["carnet"]: s["personalizado"] for s in a["socios"] if s["recibe"]} == {"1": True, "2": False}


# ── Resumen de socios para Hoy (pedido de Lauri: "ver socios activos") ──────
async def test_resumen_socios_en_cuatro_grupos(monkeypatch):
    cuotas = {**CUOTAS, "3": {"matricula": "3", "debe": 0, "categoria": "Activo"},
              "7": {"matricula": "7", "debe": 2, "categoria": "Baja"}}

    async def cmap():
        return {k: dict(v) for k, v in cuotas.items()}
    monkeypatch.setattr(auto_mail, "_cuota_map", cmap)
    r = await auto_mail.resumen_socios()
    g = {k: sorted(r["socios"][c]["carnet"] for c in v) for k, v in r["grupos"].items()}
    assert g["activos"] == ["2", "3", "5", "6"]          # en la planilla; la baja (7) no
    assert g["con_libros"] == ["1", "2"]                  # Dani (4) es baja en Koha
    assert g["deben_cuota"] == ["2", "6"]                 # Eva es becada: no cuenta
    assert g["deben_libros"] == ["2"]
    assert g["email_mal"] == ["6"]                        # "No tiene" no es un email
    assert r["socios"]["6"]["email_cargado"] == "No tiene"
    assert r["socios"]["2"]["vencidos"] == 1 and r["socios"]["2"]["atraso"] == 5
    assert r["socios"]["6"]["email"] == ""                # "No tiene" no es un email
    assert r["cuota_disponible"] is True


async def test_vence_pronto_cuenta_los_dias():
    # Ana: su libro vence en 15 días.
    assert await _a_quienes(incluir_pronto=True, dias_pronto=7) == []
    assert await _a_quienes(incluir_pronto=True, dias_pronto=15) == ["1"]
    recs = (await auto_mail._socios_recipients(_rep(incluir_pronto=True, dias_pronto=15)))["recipients"]
    assert recs[0]["vars"]["pronto"] == "• Rayuela (vence 11/12/2026)"
    a = await auto_mail.audiencia(_rep(incluir_pronto=True, dias_pronto=15))
    ana = next(s for s in a["socios"] if s["carnet"] == "1")
    assert ana["motivos"] == ["pronto"] and ana["pronto"] == 1 and ana["pronto_vence"] == "2026-12-11"
