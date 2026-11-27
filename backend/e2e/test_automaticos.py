"""Envíos automáticos: la pantalla "carta" (Para / Cuándo / Asunto / texto) y lo que sale.

Datos de prueba (ver datos.py): Ana (vencido, debe cuota), Bruno (un libro al día),
Carla (vencido, sin mail, nunca pagó) y Diego (de baja).

Acá estuvo el {{meses_debe}} que salía 0: la planilla de cuotas solo se leía con
"Deben cuota" en Para. Estas pruebas usan las etiquetas de cuota sin ese grupo.
"""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from app import etiquetas

from . import datos
from .ayudas import ir_a


def _etiquetas(juego: str) -> list[str]:
    return [x["etiqueta"] for g in etiquetas.catalogo()[juego] for x in g["items"]]


def _cuerpo_con_todas(juego: str) -> str:
    return "\n".join(f"{e}=[{{{{{e}}}}}]" for e in _etiquetas(juego))


def _leer(texto: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in re.finditer(r"^(\w+)=\[(.*?)\]$", texto, re.S | re.M)}


def _vence(delta: int) -> str:
    return datos.HOY.fromordinal(datos.HOY.toordinal() + delta).strftime("%d/%m/%Y")


def _abrir(page: Page, nombre: str) -> None:
    ir_a(page, "auto")
    page.locator(".env-item", has_text=nombre).click()
    expect(page.locator("#a_nombre")).to_have_value(nombre)


def _guardado(page: Page) -> None:
    page.locator("#a_nombre").focus()          # saca el foco del texto: dispara el guardado
    expect(page.locator("#a_status")).to_contain_text("Guardado")


def _escribir(page: Page, asunto: str, cuerpo: str, pie: str = "") -> None:
    page.locator("#a_subject").fill(asunto)
    page.locator("#a_body").fill(cuerpo)
    page.locator("#a_footer").fill(pie)
    _guardado(page)


def _recibe(page: Page) -> int:
    expect(page.locator("#a_aud.cargando")).to_have_count(0)          # ya llegó el cálculo nuevo
    expect(page.locator('#a_aud_n[data-listo="1"]')).to_be_visible()   # y terminó de contar
    return int(page.locator("#a_aud_n").inner_text())


def _enviar_ahora(page: Page) -> None:
    page.locator("#a_run").click()
    page.locator("#ucYes").click()
    expect(page.locator("#a_result .msg")).to_be_visible()
    expect(page.locator("#a_result .msg.error")).to_have_count(0)


def _quitar_todos_los_grupos(page: Page) -> None:
    chips = page.locator("#a_para .chip-g")
    while (n := chips.count()):
        chips.first.locator("[data-quitar]").click()
        expect(chips).to_have_count(n - 1)          # se va con una animación corta
    expect(page.locator("#a_para .para-vacio")).to_be_visible()


def _agregar_grupo(page: Page, grupo: str) -> None:
    page.locator("#a_agregar").click()
    page.locator(f'.para-menu [data-add="{grupo}"]').click()
    expect(page.locator(f'#a_para .chip-g[data-g="{grupo}"]')).to_be_visible()


def _nuevo_envio(page: Page, nombre: str) -> None:
    ir_a(page, "auto")
    page.locator("#autoAdd").click()
    page.locator("#nrNombre").fill(nombre)
    expect(page.locator('input[name="nrTipo"][value="socios"]')).to_be_checked()   # por defecto: a socios
    page.locator("#nrOk").click()
    expect(page.locator("#a_nombre")).to_have_value(nombre)


# ── Lo que sale en cada mail ─────────────────────────────────────────────────
def test_a_socios_cada_etiqueta_llega_con_su_dato(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    expect(page.locator('#a_para .chip-g[data-g="cuota"]')).to_have_count(0)   # sin "Deben cuota"
    _escribir(page, "{{nombre}} debe {{ meses_debe }}", _cuerpo_con_todas("socio"))
    _enviar_ahora(page)

    por_socio = {m["to"]: m for m in bandeja}
    assert set(por_socio) == {"ana@example.org", "bruno@example.org"}   # Carla no tiene mail
    debe, impagos = datos.deuda_ana()

    ana = por_socio["ana@example.org"]
    assert ana["subject"] == f"Ana debe {debe}"
    esperado = {
        "nombre": "Ana", "apellido": "Pérez", "carnet": "100", "email": "ana@example.org",
        "vencidos": "• Rayuela", "activos": "ninguno",
        "prestamos": f"• Rayuela (vence {_vence(-10)})",
        "cantidad_vencidos": "1", "cantidad_activos": "0", "cantidad_prestamos": "1", "pronto": "ninguno",
        "meses_debe": debe, "meses_impagos": impagos, "ultimo_mes_pago": datos.ULTIMO_PAGO_ANA,
    }
    assert set(esperado) == set(_etiquetas("socio"))
    assert _leer(ana["plain"]) == esperado

    bruno = _leer(por_socio["bruno@example.org"]["plain"])
    assert bruno["activos"] == f"• Ficciones (vence {_vence(3)})"
    assert bruno["pronto"] == f"• Ficciones (vence {_vence(3)})"          # vence en 3 días (lo que toma por defecto)
    assert bruno["meses_debe"] == "0" and bruno["meses_impagos"] == "—"
    for m in bandeja:
        assert "{{" not in m["plain"] and "{{" not in m["html"]


def test_resumen_interno_cada_etiqueta_llega_con_su_dato(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Resumen interno")
    expect(page.locator("#a_aud")).to_contain_text("No le llega a ningún socio")
    page.locator("#a_to").fill("equipo@example.org")
    _escribir(page, "Resumen del {{fecha}}", _cuerpo_con_todas("interno"))
    _enviar_ahora(page)
    expect(page.locator("#a_result")).to_contain_text("Enviado a equipo@example.org")

    assert len(bandeja) == 1
    m = bandeja[0]
    assert m["to"] == "equipo@example.org"
    salio = _leer(m["plain"])
    assert set(salio) == set(_etiquetas("interno"))
    assert salio["fecha"] == datos.HOY.strftime("%d/%m/%Y")
    assert m["subject"] == f"Resumen del {salio['fecha']}"
    assert salio["total_vencidos"] == "2"                      # Ana y Carla
    assert "Rayuela" in salio["lista_vencidos"] and "Operación masacre" in salio["lista_vencidos"]
    assert salio["total_socios_deben"] == "2"
    assert salio["total_activos"] == "1" and "Ficciones" in salio["lista_activos"]
    assert salio["total_deudores_cuota"] == "2"                # Ana y Carla; Diego es baja
    assert "Pérez" in salio["lista_cuotas"] and "López" in salio["lista_cuotas"]
    assert "Díaz" not in salio["lista_cuotas"]
    assert f"último pago: {datos.ULTIMO_PAGO_ANA}" in salio["lista_cuotas"]
    assert "{{" not in m["plain"]


# ── Para: a quién le llega ───────────────────────────────────────────────────
def test_para_todos_los_socios_le_llega_aunque_no_tengan_libros_ni_deuda(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo_envio(page, "Fin de año")
    _quitar_todos_los_grupos(page)
    expect(page.locator("#a_run")).to_be_disabled()           # sin grupos no se puede mandar
    _agregar_grupo(page, "todos")
    expect(page.locator("#a_para .chip-g")).to_have_count(1)
    assert _recibe(page) == 2                                  # Ana y Bruno; Carla sin mail, Diego de baja
    expect(page.locator("#a_run")).to_have_text("Enviar ahora a 2 socios")
    _escribir(page, "¡Fin de año!", "Hola {{nombre}}, te esperamos el 12.\n\nTus libros:\n{{prestamos}}")
    _enviar_ahora(page)
    assert sorted(m["to"] for m in bandeja) == ["ana@example.org", "bruno@example.org"]
    bruno = next(m for m in bandeja if m["to"] == "bruno@example.org")
    assert bruno["plain"].startswith("Hola Bruno, te esperamos el 12.\n\nTus libros:\n• Ficciones")


def test_para_cambia_quienes_reciben_y_el_panel_lo_muestra(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo_envio(page, "Solo al día")
    _quitar_todos_los_grupos(page)
    assert _recibe(page) == 0
    _agregar_grupo(page, "al_dia")
    expect(page.locator("#a_aud_n")).to_have_text("1")          # solo Bruno
    _agregar_grupo(page, "cuota")
    expect(page.locator("#a_aud_n")).to_have_text("2")          # + Ana, que debe
    page.locator('#a_para [data-quitar="al_dia"]').click()
    expect(page.locator("#a_aud_n")).to_have_text("1")          # queda Ana
    _escribir(page, "Cuota", "Hola {{nombre}}")
    _enviar_ahora(page)
    assert [m["to"] for m in bandeja] == ["ana@example.org"]

    # Queda guardado: al volver a entrar, Para dice lo mismo.
    page.reload()
    _abrir(page, "Solo al día")
    expect(page.locator("#a_para .chip-g")).to_have_count(1)
    expect(page.locator('#a_para .chip-g[data-g="cuota"]')).to_be_visible()
    expect(page.locator(".env-item.active")).to_contain_text("Para socios con deuda de cuota")


def test_vencidos_desde_cuantos_dias(bibliotecaria: Page):
    page = bibliotecaria
    _nuevo_envio(page, "Vencidos")
    _quitar_todos_los_grupos(page)
    _agregar_grupo(page, "vencidos")
    expect(page.locator("#a_aud_n")).to_have_text("1")          # Ana (10 días); Carla vencida pero sin mail
    page.locator("#a_umbral").fill("11")
    page.locator("#a_umbral").press("Enter")
    page.locator("#a_umbral").blur()
    expect(page.locator("#a_aud_n")).to_have_text("0")          # Ana tiene 10 días de atraso, no 11


def test_le_llega_a_explica_por_que(bibliotecaria: Page):
    page = bibliotecaria
    _nuevo_envio(page, "Explicar")
    _quitar_todos_los_grupos(page)
    _agregar_grupo(page, "vencidos")
    buscar = page.locator("#a_buscar")
    res = page.locator("#a_buscar_res")
    buscar.fill("gomez")                                        # sin tilde también lo encuentra
    expect(res).to_contain_text("Gómez, Bruno")
    expect(res).to_contain_text("No lo recibe: tiene 1 libro al día, pero «Libros al día» no está en Para y «Vence pronto» tampoco está.")
    buscar.fill("perez")
    expect(res).to_contain_text("Lo recibe porque tiene 1 libro vencido (hace 10 días).")
    buscar.fill("Carla")
    expect(res).to_contain_text("no tiene email cargado en Koha")
    buscar.fill("Díaz")                                         # de baja: no aparece
    expect(res).to_contain_text("No hay ningún socio")


def test_sacar_a_uno_de_la_lista(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    assert _recibe(page) == 2
    page.locator("#a_buscar").fill("Bruno")
    page.locator("#a_buscar_res").get_by_role("button", name="Sacar de la lista").click()
    expect(page.locator("#a_aud_n")).to_have_text("1")
    expect(page.locator("#a_buscar_res")).to_contain_text("Lo sacaste de la lista a mano")
    expect(page.locator("#a_status")).to_contain_text("Guardado")

    page.locator("#a_ver_lista").click()
    expect(page.locator("#a_lista")).to_contain_text("Sacados a mano (1)")
    _enviar_ahora(page)
    assert [m["to"] for m in bandeja] == ["ana@example.org"]


# ── El texto ─────────────────────────────────────────────────────────────────
def test_los_datos_se_insertan_como_etiquetas_y_se_guardan(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo_envio(page, "Etiquetas")
    _quitar_todos_los_grupos(page)
    _agregar_grupo(page, "al_dia")
    cuerpo = page.locator("#a_body")
    cuerpo.fill("")
    cuerpo.click()
    page.keyboard.type("Hola ")
    page.locator('[data-ins="nombre"]').click()
    page.keyboard.type(", estos son tus libros:")
    page.keyboard.press("Enter")
    page.locator('[data-ins="prestamos"]').click()
    page.locator("#a_subject").fill("Tus libros")                 # sin asunto no deja mandar
    expect(cuerpo.locator(".dato")).to_have_count(2)
    expect(cuerpo.locator(".dato").nth(1)).to_have_text("Todos sus libros")   # nombre legible, no {{…}}
    _guardado(page)

    page.reload()
    _abrir(page, "Etiquetas")
    expect(page.locator("#a_body .dato")).to_have_text(["Nombre", "Todos sus libros"])
    _enviar_ahora(page)
    assert len(bandeja) == 1
    assert bandeja[0]["plain"].startswith(f"Hola Bruno, estos son tus libros:\n• Ficciones (vence {_vence(3)})")


def test_ver_como_llega_muestra_el_mail_de_un_socio(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    _escribir(page, "Hola {{nombre}}", "Debés {{meses_debe}} meses ({{meses_impagos}}).")
    page.locator("#a_ver").click()
    modal = page.locator(".modal-mail")
    expect(modal).to_contain_text("Asunto: Hola")
    expect(modal.frame_locator("iframe").locator("body")).to_contain_text(re.compile(r"Debés \d+ meses"))
    page.locator("#mmCerrar").click()

    # El de un socio puntual, aunque hoy no le toque.
    _quitar_todos_los_grupos(page)
    _agregar_grupo(page, "vencidos")
    page.locator("#a_buscar").fill("Bruno")
    page.locator("#a_buscar_res").get_by_role("button", name="Ver su mail").click()
    expect(modal).to_contain_text("Gómez, Bruno")
    expect(modal).to_contain_text("hoy no le toca")
    expect(modal.frame_locator("iframe").locator("body")).to_contain_text("Debés 0 meses")
    assert bandeja == []                                       # ver no manda nada


# ── Probar, crear, borrar, historial ─────────────────────────────────────────
def test_probar_manda_una_muestra_a_mi_mail(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    _escribir(page, "Hola {{nombre}}", "Hola {{nombre}}")
    page.locator("#a_probar").click()
    page.locator("#a_testto").fill("yo@example.org")
    page.locator("#a_test").click()
    expect(page.locator("#a_result")).to_contain_text("Prueba (1 muestra) enviada a yo@example.org")
    assert len(bandeja) == 1 and bandeja[0]["to"] == "yo@example.org"
    assert bandeja[0]["plain"].startswith("Hola ")
    assert "{{" not in bandeja[0]["plain"]


def test_crear_y_borrar_un_envio(bibliotecaria: Page):
    page = bibliotecaria
    _nuevo_envio(page, "Cuotas mensual")
    expect(page.locator("#autoTabs")).to_contain_text("Cuotas mensual")
    page.locator("#a_subject").fill("Asunto guardado")
    _guardado(page)
    page.reload()
    _abrir(page, "Cuotas mensual")
    expect(page.locator("#a_subject")).to_have_value("Asunto guardado")

    page.locator("#a_del").click()
    page.locator("#ucYes").click()
    expect(page.locator("#autoTabs")).not_to_contain_text("Cuotas mensual")


def test_que_salga_solo(bibliotecaria: Page):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    expect(page.locator("#a_cuando_txt")).to_contain_text("En pausa")
    page.locator("#a_enabled").check()
    expect(page.locator("#a_cuando_txt")).to_have_text("Sale solo")
    expect(page.locator("#a_proximo")).to_contain_text("próximo")
    page.locator("#a_cada").select_option("30")
    expect(page.locator("#a_status")).to_contain_text("Guardado")
    expect(page.locator(".env-item.active")).to_contain_text("Sale solo")
    page.reload()
    _abrir(page, "Recordatorio a socios")
    expect(page.locator("#a_enabled")).to_be_checked()
    expect(page.locator("#a_cada")).to_have_value("30")


def test_lo_enviado_queda_en_el_historial_del_envio(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _abrir(page, "Recordatorio a socios")
    _escribir(page, "Hola {{nombre}}", "Hola {{nombre}}")
    _enviar_ahora(page)
    expect(page.locator("#a_ultimo")).to_contain_text("Último envío")
    page.locator("#a_mas summary").click()
    hist = page.locator("#a_history")
    expect(hist.locator(".hist-item")).to_have_count(1)
    expect(hist.locator(".hist-m").first).to_contain_text("2")
    expect(hist).to_contain_text("llegaron")
    hist.locator(".hist-toggle").click()
    expect(hist.locator(".hist-d")).to_have_count(3)
    expect(hist).to_contain_text("sin email")


def test_vence_pronto_avisa_antes(bibliotecaria: Page, bandeja):
    page = bibliotecaria
    _nuevo_envio(page, "Tu libro vence pronto")
    _quitar_todos_los_grupos(page)
    _agregar_grupo(page, "pronto")
    expect(page.locator("#a_pronto")).to_have_value("3")
    expect(page.locator("#a_aud_n")).to_have_text("1")                      # Bruno: vence en 3 días
    page.locator("#a_buscar").fill("Bruno")
    expect(page.locator("#a_buscar_res")).to_contain_text("Lo recibe porque le vence un libro el")
    page.locator("#a_pronto").fill("2")
    page.locator("#a_pronto").press("Enter")
    page.locator("#a_pronto").blur()
    expect(page.locator("#a_aud_n")).to_have_text("0")
    page.locator("#a_pronto").fill("3")
    page.locator("#a_pronto").blur()
    expect(page.locator("#a_aud_n")).to_have_text("1")
    _escribir(page, "Tu libro vence pronto", "Hola {{nombre}}, te recordamos:\n{{pronto}}")
    _enviar_ahora(page)
    assert [m["to"] for m in bandeja] == ["bruno@example.org"]
    assert f"• Ficciones (vence {_vence(3)})" in bandeja[0]["plain"]
