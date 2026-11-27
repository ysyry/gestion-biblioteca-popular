"""Mails a socios elegidos a mano (lo que antes era "Escribir", ahora dentro de Envíos → Mails).

La prueba de fondo arma un mensaje con TODAS las etiquetas que ofrece la pantalla y
revisa, en el mail ya armado que la app le mandaría al socio, que cada una salió con
su dato. Así se ataja lo que pasó con {{meses_debe}}, que salía 0.

Datos (ver datos.py): Ana (vencido, debe cuota), Bruno (un libro al día),
Carla (vencido, sin mail) y Diego (de baja).
"""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from app import etiquetas

from . import datos
from .ayudas import ir_a


def _todas_las_etiquetas() -> list[str]:
    return [x["etiqueta"] for g in etiquetas.catalogo()["socio"] for x in g["items"]]


def _cuerpo_con_todas() -> str:
    """Una línea por etiqueta: `nombre=[{{nombre}}]`, fácil de leer de vuelta."""
    return "\n".join(f"{e}=[{{{{{e}}}}}]" for e in _todas_las_etiquetas())


def _leer(texto: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"^(\w+)=\[(.*?)\]$", texto, re.S | re.M)}


def _vence(delta: int) -> str:
    return datos.HOY.fromordinal(datos.HOY.toordinal() + delta).strftime("%d/%m/%Y")


def _nuevo(page: Page, nombre: str = "Aviso") -> None:
    ir_a(page, "auto")
    page.locator("#autoAdd").click()
    page.locator("#nrNombre").fill(nombre)
    expect(page.locator('input[name="nrModo"][value="una_vez"]')).to_be_checked()   # por defecto: una vez
    page.locator("#nrOk").click()
    expect(page.locator("#a_nombre")).to_have_value(nombre)
    expect(page.locator("#a_cuando_txt")).to_have_text("Una vez")
    expect(page.locator("#a_para .para-vacio")).to_be_visible()                      # arranca sin nadie
    expect(page.locator("#a_aud .aud-num")).to_be_visible()


def _sumar(page: Page, termino: str, carnet: str) -> None:
    if page.locator("#a_elegir_q").count() == 0:
        page.locator("#a_agregar").click()
        page.locator('.para-menu [data-add="elegido"]').click()
    page.locator("#a_elegir_q").fill(termino)
    page.locator(f'#a_elegir_res [data-sumar="{carnet}"]').click()
    expect(page.locator(f'#a_para [data-elegido="{carnet}"]')).to_be_visible()


def _escribir(page: Page, asunto: str, cuerpo: str, pie: str = "") -> None:
    page.locator("#a_subject").fill(asunto)
    page.locator("#a_body").fill(cuerpo)
    page.locator("#a_footer").fill(pie)
    page.locator("#a_nombre").focus()
    expect(page.locator("#a_status")).to_contain_text("Guardado")


def _listo(page: Page) -> None:
    expect(page.locator("#a_aud.cargando")).to_have_count(0)
    expect(page.locator('#a_aud_n[data-listo="1"]')).to_be_visible()


def _enviar_de_verdad(page: Page) -> None:
    page.locator("#a_run").click()
    page.locator("#ucYes").click()
    expect(page.locator("#a_result .msg")).to_be_visible()
    expect(page.locator("#a_result .msg.error")).to_have_count(0)


def test_cada_etiqueta_llega_con_su_dato(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    _sumar(page, "Pérez", "100")
    _sumar(page, "Gómez", "200")
    _listo(page)
    expect(page.locator("#a_aud_n")).to_have_text("2")
    _escribir(page, "Hola {{nombre}}", _cuerpo_con_todas())
    _enviar_de_verdad(page)

    por_socio = {m["to"]: m for m in bandeja}
    assert set(por_socio) == {"ana@example.org", "bruno@example.org"}
    debe, impagos = datos.deuda_ana()
    assert _leer(por_socio["ana@example.org"]["plain"]) == {
        "nombre": "Ana", "apellido": "Pérez", "carnet": "100", "email": "ana@example.org",
        "vencidos": "• Rayuela", "activos": "ninguno", "prestamos": f"• Rayuela (vence {_vence(-10)})",
        "cantidad_vencidos": "1", "cantidad_activos": "0", "cantidad_prestamos": "1", "pronto": "ninguno",
        "meses_debe": debe, "meses_impagos": impagos, "ultimo_mes_pago": datos.ULTIMO_PAGO_ANA,
    }
    bruno = _leer(por_socio["bruno@example.org"]["plain"])
    assert bruno["activos"] == f"• Ficciones (vence {_vence(3)})" and bruno["meses_debe"] == "0"
    for m in bandeja:
        assert "{{" not in m["plain"] and "{{" not in m["html"]
    # En la lista de envíos queda como "mandado".
    expect(page.locator(".env-item.active")).to_contain_text("Una vez · mandado")


def test_la_vista_previa_coincide_con_lo_que_se_manda(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    _sumar(page, "Pérez", "100")
    _escribir(page, "Hola {{nombre}}", "Debés {{meses_debe}} meses ({{meses_impagos}}).")
    page.locator("#a_ver").click()
    cuerpo = page.locator(".modal-mail").frame_locator("iframe").locator("body")
    debe, impagos = datos.deuda_ana()
    expect(cuerpo).to_contain_text(f"Debés {debe} meses ({impagos}).")
    page.locator("#mmCerrar").click()
    _enviar_de_verdad(page)
    assert bandeja[0]["plain"].startswith(f"Debés {debe} meses ({impagos}).")


def test_vencidos_y_socio_sin_mail(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    page.locator("#a_agregar").click()
    page.locator('.para-menu [data-add="vencidos"]').click()
    _listo(page)
    expect(page.locator("#a_aud_n")).to_have_text("1")                       # Ana; Carla no tiene mail
    expect(page.locator("#a_aud")).to_contain_text("1 socio más cumple, pero no tiene un email que sirva")
    _escribir(page, "Vencidos", "Hola {{nombre}}")
    _enviar_de_verdad(page)
    assert [m["to"] for m in bandeja] == ["ana@example.org"]


def test_mensaje_personalizado_solo_para_un_socio(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    _sumar(page, "Pérez", "100")
    _sumar(page, "Gómez", "200")
    _escribir(page, "Novedades para {{nombre}}", "Hola {{nombre}}, debés {{meses_debe}} meses.")
    page.locator("#a_buscar").fill("Ana")
    page.locator("#a_buscar_res").get_by_role("button", name="Personalizar su mail").click()
    page.locator("#mBody").fill("Ana, te esperamos el sábado. Debés {{meses_debe}} meses.")
    page.locator("#mSave").click()
    expect(page.locator("#a_buscar_res")).to_contain_text("mensaje personalizado")

    _enviar_de_verdad(page)
    por_socio = {m["to"]: m for m in bandeja}
    debe, _ = datos.deuda_ana()
    assert por_socio["ana@example.org"]["plain"] == f"Ana, te esperamos el sábado. Debés {debe} meses."
    assert por_socio["ana@example.org"]["subject"] == "Novedades para Ana"
    assert por_socio["bruno@example.org"]["plain"].startswith("Hola Bruno, debés 0 meses.")


def test_prueba_manda_una_sola_muestra_a_la_direccion_indicada(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    _sumar(page, "Pérez", "100")
    _sumar(page, "Gómez", "200")
    _escribir(page, "Prueba", "Hola {{nombre}} ({{carnet}})")
    page.locator("#a_probar").click()
    page.locator("#a_testto").fill("yo@example.org")
    page.locator("#a_test").click()
    expect(page.locator("#a_result")).to_contain_text("Prueba (1 muestra) enviada a yo@example.org")
    assert len(bandeja) == 1 and bandeja[0]["to"] == "yo@example.org"
    assert bandeja[0]["plain"].startswith("Hola Bruno (200)")   # la muestra es el primero de la lista (Gómez)


def test_tocar_un_dato_lo_inserta_y_la_ayuda_lo_explica(bibliotecaria: Page):
    page = bibliotecaria
    _nuevo(page)
    cuerpo = page.locator("#a_body")
    cuerpo.fill("")
    cuerpo.click()
    page.keyboard.type("Hola ")
    page.locator('[data-ins="nombre"]').click()
    expect(cuerpo.locator(".dato")).to_have_text(["Nombre"])
    # Al pasar el mouse por un dato: qué pone y un ejemplo.
    page.locator("#a_ins_mas").click()
    chip = page.locator('[data-ins="meses_impagos"]')
    expect(chip).to_have_attribute("title", re.compile(r"Cuáles son esos meses.*\nEj\.: Jul, Ago, Sep", re.S))
    # La ayuda explica todas las etiquetas.
    page.locator("#a_insertar .help-btn").click()
    expect(page.locator(".help-list")).to_contain_text("{{ultimo_mes_pago}}")
    expect(page.locator(".help-row")).to_have_count(len(_todas_las_etiquetas()))
    page.locator("#ayudaOk").click()


def test_sin_asunto_no_se_manda(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page)
    _sumar(page, "Pérez", "100")
    _escribir(page, "", "Hola")
    page.locator("#a_probar").click()
    page.locator("#a_testto").fill("yo@example.org")
    page.locator("#a_test").click()
    expect(page.locator("#a_result")).to_contain_text("Completá asunto y cuerpo")
    assert bandeja == []


def test_lo_enviado_queda_en_el_historial(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo(page, "Aviso del historial")
    _sumar(page, "Pérez", "100")
    _escribir(page, "Aviso del historial", "Hola {{nombre}}")
    _enviar_de_verdad(page)
    ir_a(page, "envios")
    fila = page.locator("#enviosView .hist-item", has_text="Aviso del historial")
    expect(fila.locator(".hist-m").first).to_contain_text("1")
    expect(fila).to_contain_text("llegaron")


def test_desde_la_ficha_escribirle_crea_un_envio_con_el_socio(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    page.locator("#buscaGlobal").fill("Pérez")
    page.keyboard.press("Enter")
    page.locator("#tableWrap tbody tr", has_text="Ana").click()
    page.locator("#fichaView").get_by_role("button", name="Escribirle").click()
    expect(page.locator("#a_nombre")).to_have_value("Mail a Ana Pérez")
    expect(page.locator('#a_para [data-elegido="100"]')).to_contain_text("Ana Pérez")
    _listo(page)
    expect(page.locator("#a_aud_n")).to_have_text("1")
    _escribir(page, "Tu carnet", "Hola {{nombre}}, tu carnet está listo.")
    _enviar_de_verdad(page)
    assert [m["to"] for m in bandeja] == ["ana@example.org"]


def test_desde_socios_escribirles(bibliotecaria: Page):
    page = bibliotecaria
    ir_a(page, "members")
    page.locator('#padron [data-pd="deben_cuota"]').click()
    page.locator("#pdMail").click()
    expect(page.locator("#a_nombre")).to_have_value("Socios · Deben cuota")
    expect(page.locator('#a_para [data-elegido="100"]')).to_be_visible()     # Ana debe y tiene mail
    expect(page.locator('#a_para [data-elegido="300"]')).to_have_count(0)    # Carla no tiene mail
