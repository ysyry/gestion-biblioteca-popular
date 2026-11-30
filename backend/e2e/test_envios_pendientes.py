"""Un envío que no termina de salir: se entiende qué pasó y no se repite a nadie."""
from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from app import auto_mail, mail
from . import servidor
from .ayudas import ir_a


@pytest.fixture
def limite(monkeypatch):
    """El servicio de mails acepta `cupo` mails y después dice que se llegó al límite del día."""
    cupo = {"n": 1}

    def enviar(mensajes):
        out = []
        for m in mensajes:
            if cupo["n"] > 0:
                cupo["n"] -= 1
                servidor.BANDEJA.append({"to": m["to"], "subject": m["subject"], "plain": m["plain"], "html": m["html"]})
                out.append(mail._res(m, "sent"))
            else:
                out.append({**mail._res(m, "pending", mail._EXPLICA[mail.LIMITE_DIA]), "motivo": mail.LIMITE_DIA})
        return out
    monkeypatch.setattr(mail, "_send_sync", enviar)
    return cupo


def _envio(page: Page) -> None:
    rep = auto_mail.add_report("socios", "Fin de año")
    auto_mail.update_report(rep["id"], {"para_todos": True, "subject": "Fin de año", "body": "Hola {{nombre}}"})
    page.evaluate(f"autoSel='{rep['id']}'")
    ir_a(page, "auto")
    expect(page.locator("#a_aud")).to_contain_text("2")


def _mandar(page: Page) -> None:
    page.locator("#a_run").click()
    page.locator("#ucYes").click()


def test_queda_pendiente_se_explica_y_se_termina(bibliotecaria: Page, limite):
    page = bibliotecaria
    _envio(page)
    _mandar(page)
    pend = page.locator("#a_pend")
    expect(pend).to_contain_text("Salió a 1 socio. Falta 1.")
    expect(pend).to_contain_text("Se llegó al máximo de mails por día.")
    expect(pend).to_contain_text("La app sigue sola el")
    expect(page.locator("body")).not_to_contain_text("429")

    ir_a(page, "hoy")                                              # avisa en Hoy y lleva al envío
    tarea = page.locator(".hoy-tarea", has_text="«Fin de año»: falta 1 de 2")
    tarea.get_by_role("button", name="Ver").click()
    expect(pend).to_contain_text("Falta 1")

    expect(page.locator("#a_run")).to_be_hidden()                  # no se ofrece repetirlo a todos
    limite["n"] = 10
    page.get_by_role("button", name="Mandar ahora al socio que falta").click()
    expect(page.locator("#a_result")).to_contain_text("Se mandó a 1 socio más")
    expect(pend).to_be_empty()
    expect(page.locator("#a_run")).to_be_visible()
    para = [m["to"] for m in servidor.BANDEJA]
    assert len(para) == len(set(para)) == 2                        # nadie lo recibió dos veces
    ir_a(page, "hoy")
    expect(page.locator(".hoy-tarea", has_text="«Fin de año» terminó de mandarse")).to_be_visible()


def test_ver_quienes_faltan_y_no_mandarles(bibliotecaria: Page, limite):
    page = bibliotecaria
    _envio(page)
    _mandar(page)
    page.locator("#pendVer").click()
    expect(page.locator(".modal")).to_contain_text("Falta 1")
    page.locator("#ucYes").click()
    page.locator("#pendNo").click()
    page.locator("#ucYes").click()
    expect(page.locator("#a_pend")).to_be_empty()
    assert len(servidor.BANDEJA) == 1


def test_una_pestana_vieja_no_repite_el_envio(bibliotecaria: Page, limite):
    """Otra compu lo dejó a medias y esta pantalla todavía muestra «Enviar ahora»."""
    page = bibliotecaria
    _envio(page)
    _mandar(page)
    expect(page.locator("#a_pend")).to_contain_text("Falta 1")
    page.evaluate("document.getElementById('a_run').classList.remove('con-pend')")
    limite["n"] = 10
    page.locator("#a_run").click()
    expect(page.locator(".modal")).to_contain_text("Este envío todavía no terminó")
    page.locator("#ucYes").click()
    expect(page.locator("#a_result")).to_contain_text("Se mandó a 1 socio más")
    assert len(servidor.BANDEJA) == 2
