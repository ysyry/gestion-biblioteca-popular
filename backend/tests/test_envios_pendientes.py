"""Un envío que no termina de salir: frena, recuerda a quién le falta y no repite a nadie."""
from datetime import datetime, timedelta, timezone

import pytest

from app import auto_mail, historial, mail

QUOTA = '{"message":"You have reached your daily email sending quota.","name":"daily_quota_exceeded","statusCode":429}'
RATE = '{"message":"Too many requests. You can only make 10 requests per second","statusCode":429}'


class Resp:
    def __init__(self, code=200, text="", headers=None):
        self.status_code, self.text, self.headers = code, text, headers or {}

    def json(self):
        return {"id": "x"}


@pytest.fixture
def resend(monkeypatch):
    """Resend de mentira: `guion(n, payload)` decide la respuesta del pedido n."""
    import httpx
    estado = {"pedidos": [], "guion": lambda n, p: Resp()}

    class Cliente:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, json, headers):
            estado["pedidos"].append((json["to"][0], headers.get("Idempotency-Key")))
            r = estado["guion"](len(estado["pedidos"]), json)
            if isinstance(r, Exception):
                raise r
            return r
    monkeypatch.setattr(httpx, "Client", Cliente)
    monkeypatch.setattr(mail.time, "sleep", lambda s: None)
    monkeypatch.setattr(mail.settings, "mail_provider", "resend")
    monkeypatch.setattr(mail.settings, "resend_api_key", "re_x")
    monkeypatch.setattr(mail.settings, "mail_dry_run", False)
    return estado


@pytest.fixture
def socios(store, monkeypatch):
    """Cuatro socios con mail y uno sin."""
    members = {str(c): {"cardnumber": str(c), "firstname": f"N{c}", "surname": f"A{c}",
                        "email": f"s{c}@x.org" if c < 5 else "", "categorycode": "AD"} for c in range(1, 6)}

    async def datos(leer_cuota, estricto=True):
        return {"by": {}, "info": {}, "cm": {}, "members": members, "cuota_ok": False}
    monkeypatch.setattr(auto_mail, "_datos_socios", datos)
    auto_mail._save({"reports": [], "_last_run": {}, "_ver": 99})
    rep = {"id": "r5", "nombre": "Fin de año", "tipo": "socios", "para_todos": True,
           "subject": "Hola {{nombre}}", "body": "Texto", "footer": ""}
    monkeypatch.setattr(auto_mail, "get_report", lambda rid: rep if rid == "r5" else None)
    return {"members": members, "rep": rep}


def msgs(n):
    return [{"to": f"s{i}@x.org", "from": "b@x.org", "subject": "S", "plain": "p", "html": "h",
             "idx": i, "clave": f"k{i}"} for i in range(n)]


def test_al_llegar_al_limite_frena(resend):
    resend["guion"] = lambda n, p: Resp() if n <= 2 else Resp(429, QUOTA)
    r = mail._send_resend(msgs(6))
    assert [x["status"] for x in r] == ["sent", "sent"] + ["pending"] * 4
    assert len(resend["pedidos"]) == 3                       # no insiste uno por uno
    assert r[3]["detail"] == "Se llegó al máximo de mails por día." and r[3]["motivo"] == "limite_dia"


def test_velocidad_se_reintenta_con_la_misma_clave(resend):
    resend["guion"] = lambda n, p: Resp(429, RATE, {"retry-after": "1"}) if n == 1 else Resp()
    assert mail._send_resend(msgs(1))[0]["status"] == "sent"
    assert [k for _, k in resend["pedidos"]] == ["k0", "k0"]


def test_en_duda_no_queda_pendiente(resend):
    """Se cortó la conexión y después llegó el límite: pudo haber salido, no se repite solo."""
    resend["guion"] = lambda n, p: OSError("corte") if n == 1 else Resp(429, QUOTA)
    assert mail._send_resend(msgs(1))[0]["status"] == "error"


def test_sin_clave_un_corte_no_se_reintenta(resend):
    resend["guion"] = lambda n, p: OSError("corte")
    mail._send_resend([{**msgs(1)[0], "clave": None}])
    assert len(resend["pedidos"]) == 1


def test_explica_los_errores_viejos():
    assert mail.explicar("Resend 429: " + QUOTA) == "Se llegó al máximo de mails por día."
    assert mail.explicar("Resend 429: " + RATE) == "El servicio de mails estaba ocupado."
    assert "Koha" in mail.explicar("Resend 422: invalid to")
    assert mail.explicar("socio sin email") == "socio sin email"


async def test_quien_no_sabe_seguir_recibe_error(resend):
    resend["guion"] = lambda n, p: Resp(429, QUOTA)
    r = await mail.send_campaign("s", "b", [{"email": "a@b.com", "vars": {}}], dry_run=False)
    assert r["resultados"][0]["status"] == "error" and r["pendientes"] == 0


async def test_corta_y_despues_sigue_solo_con_los_que_faltan(resend, socios):
    resend["guion"] = lambda n, p: Resp() if n <= 2 else Resp(429, QUOTA)
    out = await auto_mail.run_report(socios["rep"])
    h = historial.listar()[0]
    assert (h["enviados"], h["pendientes"], h["sin_email"], h["errores"]) == (2, 2, 1, 0)
    assert h["motivo_pendiente"] == "limite_dia" and h["reanudar_desde"] == out["result"]["reanudar_desde"]
    primeros = [t for t, _ in resend["pedidos"][:2]]

    with pytest.raises(auto_mail.EnvioEnCurso):              # «Enviar ahora» otra vez: no repite
        await auto_mail.run_report(socios["rep"])
    assert len(historial.listar()) == 1

    historial.record_open(out["run_id"], 0)                  # alguien lo abre entre medio
    resend["pedidos"].clear()
    resend["guion"] = lambda n, p: Resp()
    assert (await auto_mail.reanudar(out["run_id"]))["enviados"] == 2
    assert not {t for t, _ in resend["pedidos"]} & set(primeros)
    assert all(k.endswith("-1") for _, k in resend["pedidos"])   # clave nueva: el anterior fue rechazado
    h = historial.listar()[0]
    assert (h["enviados"], h["pendientes"], h["aperturas"]) == (4, 0, 1) and h["completado"]
    assert (await auto_mail.reanudar(out["run_id"]))["enviados"] == 0   # otra vez: nada


async def test_si_la_app_se_cae_en_el_medio_queda_anotado(resend, socios, monkeypatch):
    class Caida(BaseException):
        pass

    def muere(messages, on_result=None):
        on_result(mail._res(messages[0], "sent"))
        raise Caida()
    monkeypatch.setattr(mail, "_send_resend", muere)
    with pytest.raises(Caida):
        await auto_mail.run_report(socios["rep"])
    h = historial.listar()[0]
    assert h["pendientes"] >= 3                              # nadie se pierde
    claves = {d["carnet"]: d["status"] for d in historial.crudo(h["run_id"])["destinatarios"]}
    assert claves["5"] == "skipped"


async def test_no_se_manda_a_bajas_ni_a_quien_sacaron(resend, socios):
    resend["guion"] = lambda n, p: Resp(429, QUOTA)
    out = await auto_mail.run_report(socios["rep"])
    socios["members"]["1"]["categorycode"] = "B"
    socios["rep"]["excluidos"] = ["2"]
    resend["guion"] = lambda n, p: Resp()
    resend["pedidos"].clear()
    r = await auto_mail.reanudar(out["run_id"])
    assert r["enviados"] == 2 and r["omitidos"] == 2
    assert {t for t, _ in resend["pedidos"]} == {"s3@x.org", "s4@x.org"}


async def test_si_cambian_para_no_afecta_al_envio_a_medias(resend, socios):
    resend["guion"] = lambda n, p: Resp(429, QUOTA)
    out = await auto_mail.run_report(socios["rep"])
    socios["rep"].update(para_todos=False, subject="Otro")
    resend["guion"] = lambda n, p: Resp()
    assert (await auto_mail.reanudar(out["run_id"]))["enviados"] == 4


async def test_programador_respeta_horario_limite_y_antiguedad(resend, socios, monkeypatch):
    resend["guion"] = lambda n, p: Resp(429, QUOTA)
    out = await auto_mail.run_report(socios["rep"])
    resend["guion"] = lambda n, p: Resp()
    ar = timezone(timedelta(hours=-3))
    base = datetime.now(ar).replace(minute=30)

    async def corre(cuando):
        monkeypatch.setattr(auto_mail, "_ahora_ar", lambda: cuando)
        await auto_mail.reanudar_pendientes()
        return historial.listar()[0]["pendientes"]
    assert await corre(base + timedelta(minutes=1)) == 4                       # el límite no se renovó
    assert await corre((base + timedelta(days=2)).replace(hour=22)) == 4       # de noche no
    assert await corre((base + timedelta(days=12)).replace(hour=10)) == 4      # ya pasó mucho
    assert await corre((base + timedelta(days=2)).replace(hour=10)) == 0
    assert out["run_id"]


async def test_cancelar(resend, socios):
    resend["guion"] = lambda n, p: Resp() if n == 1 else Resp(429, QUOTA)
    out = await auto_mail.run_report(socios["rep"])
    assert auto_mail.cancelar_pendientes(out["run_id"]) == 3
    h = historial.listar()[0]
    assert (h["pendientes"], h["omitidos"]) == (0, 3)
