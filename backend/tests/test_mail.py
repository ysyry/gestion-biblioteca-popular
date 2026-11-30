"""Tests del servicio de mails: render, HTML y resiliencia del envío (bug del 500)."""
import smtplib

import pytest

from app import mail


def test_render_reemplaza_variables():
    assert mail.render("Hola {{nombre}}", {"nombre": "Ana"}) == "Hola Ana"
    # variable desconocida queda intacta
    assert mail.render("Hola {{x}}", {}) == "Hola {{x}}"


def test_render_html_escapa_y_inyecta_tablas():
    out = mail.render_html("Hola {{nombre}}\n{{lista}}",
                           {"nombre": "<b>Ana</b>"}, {"lista": "<table></table>"})
    assert "&lt;b&gt;Ana&lt;/b&gt;" in out      # el valor se escapa
    assert "<br>" in out                         # el salto de línea pasa a <br>
    assert "<table></table>" in out              # el bloque HTML se inyecta crudo


def test_html_table_vacia_y_con_datos():
    assert "Ninguno" in mail.html_table(["A"], [])
    t = mail.html_table(["Libro", "Venció"], [["El Eternauta", "2024-01-01"]])
    assert "El Eternauta" in t and "<table" in t


def test_libros_table_unificada():
    # La tabla que ve el socio: columnas fijas "Libro" y "Vencimiento" (fecha).
    t = mail.libros_table([{"titulo": "Rayuela", "fecha": "2026-06-20"}])
    assert "Libro" in t and "Vencimiento" in t
    assert "Rayuela" in t and "2026-06-20" in t
    assert "(sin título)" in mail.libros_table([{"fecha": "2026-06-20"}])  # sin título → placeholder


def test_render_html_usa_tabla_de_libros_unificada():
    # Mecanismo que ahora usa también el compositor: loans → libros_table → bloque HTML.
    tabla = mail.libros_table([{"titulo": "Ficciones", "fecha": "2026-07-10"}])
    out = mail.render_html("Tus libros:\n{{por_vencer}}",
                           {"por_vencer": "• Ficciones (vence 2026-07-10)"},
                           {"por_vencer": tabla})
    assert "<table" in out and "Ficciones" in out and "Vencimiento" in out
    assert "• Ficciones" not in out          # con tabla HTML, no se usa el texto plano


async def test_send_campaign_dry_run_no_envia():
    res = await mail.send_campaign("Asunto", "Cuerpo", [{"email": "a@b.com", "vars": {}}], dry_run=True)
    assert res["simulados"] == 1 and res["enviados"] == 0
    assert res["resultados"][0]["status"] == "simulado"


async def test_send_campaign_omite_sin_email():
    res = await mail.send_campaign("S", "B", [{"email": None, "vars": {"nombre": "X"}}], dry_run=True)
    assert res["resultados"][0]["status"] == "skipped"


async def test_send_campaign_real_usa_send_sync(monkeypatch):
    monkeypatch.setattr(mail.settings, "mail_provider", "smtp")
    monkeypatch.setattr(mail.settings, "smtp_host", "smtp.test")
    enviados = {}
    def fake(msgs, on_result=None):
        enviados["n"] = len(msgs)
        return [{"email": m["to"], "status": "sent", "detail": ""} for m in msgs]
    monkeypatch.setattr(mail, "_send_sync", fake)
    res = await mail.send_campaign("S", "Hola {{nombre}}", [{"email": "a@b.com", "vars": {"nombre": "Ana"}}], dry_run=False)
    assert res["enviados"] == 1 and enviados["n"] == 1


def _msg(to):
    return {"to": to, "from": "x@y.com", "subject": "s", "plain": "p", "html": "<p>h</p>"}


def test_send_sync_no_revienta_si_no_conecta(monkeypatch):
    # BUG del 500: si no se puede conectar, debe devolver errores, NO lanzar.
    def boom():
        raise smtplib.SMTPConnectError(421, "no conecta")
    monkeypatch.setattr(mail, "_smtp_connect", boom)
    res = mail._send_sync([_msg("a@b.com"), _msg("c@d.com")])
    assert len(res) == 2
    assert all(r["status"] == "error" for r in res)


async def test_send_campaign_resend(monkeypatch):
    # Con provider=resend usa la API HTTPS (no SMTP).
    monkeypatch.setattr(mail.settings, "mail_provider", "resend")
    monkeypatch.setattr(mail.settings, "resend_api_key", "re_test")
    monkeypatch.setattr(mail.settings, "mail_from", "biblioteca@dominio.org")
    usados = {}
    def fake(msgs, on_result=None):
        usados["from"] = msgs[0]["from"]
        return [{"email": m["to"], "status": "sent", "detail": ""} for m in msgs]
    monkeypatch.setattr(mail, "_send_resend", fake)
    res = await mail.send_campaign("S", "B", [{"email": "a@b.com", "vars": {}}], dry_run=False)
    assert res["enviados"] == 1
    assert "biblioteca@dominio.org" in usados["from"]


# ── Reply-To: que las respuestas de los socios lleguen a una casilla real ──
def test_reply_to_explicito_manda(monkeypatch):
    monkeypatch.setattr(mail.settings, "mail_reply_to", "biblio@gmail.com")
    monkeypatch.setattr(mail.settings, "smtp_from", "otro@gmail.com")
    assert mail.reply_to_addr("biblioteca@dominio.org") == "biblio@gmail.com"


def test_reply_to_cae_al_gmail_si_el_remitente_es_otro(monkeypatch):
    monkeypatch.setattr(mail.settings, "mail_reply_to", "")
    monkeypatch.setattr(mail.settings, "smtp_from", "biblio@gmail.com")
    assert mail.reply_to_addr("biblioteca@dominio.org") == "biblio@gmail.com"
    # Si el remitente ya es la casilla, no hace falta Reply-To.
    assert mail.reply_to_addr("Biblio@gmail.com") == ""


def test_build_mime_pone_reply_to():
    m = {"subject": "S", "from": "a@x.org", "to": "s@y.com", "plain": "p", "html": "<p>h</p>",
         "reply_to": "biblio@gmail.com"}
    assert mail._build_mime(m)["Reply-To"] == "biblio@gmail.com"
    assert mail._build_mime({**m, "reply_to": ""})["Reply-To"] is None


def test_resend_manda_reply_to(monkeypatch):
    monkeypatch.setattr(mail.settings, "resend_api_key", "re_test")
    enviados = []

    class FakeResp:
        status_code = 200
        def json(self): return {"id": "x"}

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, json, headers):
            enviados.append(json); return FakeResp()

    import httpx
    monkeypatch.setattr(httpx, "Client", FakeClient)
    m = {"subject": "S", "from": "a@x.org", "to": "s@y.com", "plain": "p", "html": "h",
         "reply_to": "biblio@gmail.com"}
    assert mail._send_resend([m])[0]["status"] == "sent"
    assert enviados[0]["reply_to"] == ["biblio@gmail.com"]
