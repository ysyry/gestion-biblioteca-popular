"""Uso y errores: agrupar, no guardar datos de socios, podar a los 90 días."""
from datetime import datetime, timedelta, timezone

from app import storage, telemetria


def test_limpia_datos_personales():
    assert telemetria.limpiar("No llegó a ana@example.org (carnet 0012345)") == "No llegó a [email] (carnet #)"
    assert telemetria.ruta("/api/members/1234/profile?x=1") == "/api/members/…/profile"
    assert telemetria.ruta("/api/envios/4f9a8b7c6d5e") == "/api/envios/…"


def test_agrupa_errores_y_cuenta(store):
    ev = {"tipo": "error", "mensaje": "Koha no respondió (12 s)", "donde": "members", "navegador": "Chrome"}
    telemetria.registrar([ev], "laura")
    telemetria.registrar([{**ev, "mensaje": "Koha no respondió (30 s)"}], "flor")   # mismo problema
    r = telemetria.resumen(7)
    assert len(r["errores"]) == 1
    e = r["errores"][0]
    assert e["veces"] == 2 and e["usuarios"] == ["laura", "flor"] and e["nuevo"]
    assert telemetria.resolver(e["firma"])
    assert telemetria.resumen(7)["errores"] == []
    telemetria.registrar([ev], "laura")                              # si vuelve a pasar, reaparece
    assert telemetria.resumen(7)["errores"][0]["veces"] == 3


def test_uso_del_equipo_junto_y_lentas(store):
    telemetria.registrar([{"tipo": "vista", "nombre": "hoy"}, {"tipo": "vista", "nombre": "hoy"},
                          {"tipo": "accion", "nombre": "mail_enviado"},
                          {"tipo": "lento", "nombre": "members", "ms": 6000},
                          {"tipo": "raro"}, "basura"], "laura")
    telemetria.registrar([{"tipo": "vista", "nombre": "loans"}, {"tipo": "lento", "nombre": "members", "ms": 4000}], "flor")
    r = telemetria.resumen(7)
    assert r["vistas"] == [["hoy", 2], ["loans", 1]]
    assert r["acciones"] == {"mail_enviado": 1} and r["personas"] == 2
    assert r["lentas"] == [{"pantalla": "members", "veces": 2, "total_ms": 10000, "max_ms": 6000, "promedio_ms": 5000}]


def test_poda_lo_de_mas_de_90_dias(store):
    viejo = (datetime.now(timezone.utc) - timedelta(days=120)).date().isoformat()
    storage.set(telemetria.K_USO, {viejo: {"vistas": {"hoy": 9}, "acciones": {}, "personas": []}})
    telemetria.registrar([{"tipo": "vista", "nombre": "hoy"}], "laura")
    assert viejo not in storage.get(telemetria.K_USO)


def test_no_toma_mas_de_la_cuenta(store):
    assert telemetria.registrar([{"tipo": "vista", "nombre": "hoy"}] * 500, "x") == telemetria.MAX_EVENTOS


async def test_aviso_diario_solo_si_hay_algo_nuevo(store, monkeypatch):
    from app import mail
    enviados = []

    async def fake(asunto, cuerpo, recips, dry_run, test_to=None):
        enviados.append((asunto, cuerpo, recips[0]["email"]))
        return {"enviados": 1}
    monkeypatch.setattr(mail, "send_campaign", fake)
    monkeypatch.setattr(telemetria_settings(), "errores_mail_a", "dev@example.org")

    assert (await telemetria.avisar_errores_nuevos())["enviado"] is False      # nada que avisar
    telemetria.registrar([{"tipo": "error", "mensaje": "Koha no respondió", "donde": "members"}], "laura")
    r = await telemetria.avisar_errores_nuevos()
    assert r == {"enviado": True, "errores": 1}
    asunto, cuerpo, a = enviados[-1]
    assert a == "dev@example.org" and "1 error para mirar" in asunto
    assert "Koha no respondió" in cuerpo and "le pasó a: laura" in cuerpo
    assert (await telemetria.avisar_errores_nuevos())["enviado"] is False      # ya avisado: no repite
    assert len(enviados) == 1


async def test_sin_direccion_no_manda(store, monkeypatch):
    monkeypatch.setattr(telemetria_settings(), "errores_mail_a", "")
    telemetria.registrar([{"tipo": "error", "mensaje": "x", "donde": "hoy"}], "laura")
    assert (await telemetria.avisar_errores_nuevos())["enviado"] is False


def telemetria_settings():
    from app.config import settings
    return settings
