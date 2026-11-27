"""Uso y errores: lo que se usa y lo que falla queda registrado (sin datos de socios)."""
from __future__ import annotations

from playwright.sync_api import Page, expect

from .ayudas import ir_a


def _enviar(page: Page) -> None:
    page.evaluate("teleEnviar()")


def test_registra_uso_y_errores_y_se_resuelven(bibliotecaria: Page):
    page = bibliotecaria
    ir_a(page, "loans")
    ir_a(page, "members")
    page.locator("#memberQuery").fill("Gómez")
    page.locator("#memberSearchBtn").click()                       # una acción: búsqueda en Koha
    # Un error de pantalla y una pantalla lenta, como los mandaría el navegador.
    page.evaluate("""tele({tipo:'error', mensaje:'No anda el botón de ana@example.org', donde:'members'});
                     tele({tipo:'lento', nombre:'members', ms:6200});""")
    _enviar(page)
    ir_a(page, "uso")
    expect(page.locator("#pageTitle")).to_have_text("Uso y errores")
    c = page.locator("#usoContent")
    expect(c.locator(".uso-bar", has_text="Préstamos")).to_be_visible()
    expect(c.locator(".uso-acc", has_text="búsquedas en Koha")).to_contain_text("1")
    err = c.locator(".uso-err", has_text="No anda el botón")
    expect(err).to_contain_text("[email]")                         # el email no se guarda
    expect(err).not_to_contain_text("ana@example.org")
    expect(err).to_contain_text("le pasó a biblio")
    expect(c.locator(".uso-acc", has_text="Socios")).to_contain_text("6,2 s en promedio")
    err.get_by_role("button", name="✓ Resuelto").click()
    expect(c.locator(".uso-err", has_text="No anda el botón")).to_have_count(0)


def test_solo_quien_administra_ve_uso_y_errores(page: Page):
    from app import usuarios
    from .ayudas import entrar
    usuarios.crear(usuario="cultura", nombre="Cultura", rol="subcomision", password="clave-e2e", subcomision="Cultura")
    entrar(page, "cultura", "clave-e2e")
    expect(page.locator('#tabs button[data-tab="uso"]')).to_have_count(0)
    token = page.evaluate("localStorage.getItem('token')")
    r = page.request.get("/api/telemetria/resumen", headers={"Authorization": f"Bearer {token}"})
    assert r.status == 403
