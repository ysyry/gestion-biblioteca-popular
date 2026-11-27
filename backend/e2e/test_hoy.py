"""Rediseño: la pantalla Hoy, el menú en seis lugares y el buscador de arriba."""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from .ayudas import ir_a


def _reserva_hoy() -> None:
    """Con una reserva aprobada, el calendario muestra la semana (si no, pide conectar Google)."""
    from app import espacios, solicitudes
    from . import datos
    sala = next(e["id"] for e in espacios.listar(incluir_inactivos=True) if e["nombre"] == "Sala principal")
    s = solicitudes.crear({"titulo": "Asamblea", "espacio_id": sala, "inicio": f"{datos.HOY}T18:00",
                           "fin": f"{datos.HOY}T20:00"}, {"uid": None, "usuario": "o", "nombre": "O", "subcomision": "Prensa"})
    solicitudes.resolver(s["id"], "aprobar", por="biblio")


def test_entra_a_hoy_con_lo_que_hay_que_mirar(bibliotecaria: Page):
    page = bibliotecaria
    hoy = page.locator("#hoyView")
    expect(hoy).to_be_visible()                                    # es lo primero que se ve
    expect(page.locator("#pageTitle")).to_be_hidden()              # el saludo hace de título
    expect(hoy.locator(".hoy-saludo h2")).to_contain_text(re.compile(r"(Buen día|Buenas tardes|Buenas noches), biblio"))
    tareas = hoy.locator(".hoy-tarea")
    vencidos = tareas.filter(has_text="2 libros vencidos")
    expect(vencidos.locator(".hoy-socio")).to_have_text(["Pérez, Ana", "López, Carla"])   # el más atrasado primero
    vence = tareas.filter(has_text="1 libro vence en los próximos 7 días")
    expect(vence.locator(".hoy-socio")).to_have_text(["Gómez, Bruno"])                   # en 3 días
    expect(vence).to_contain_text("vence")
    nums = hoy.locator(".hoy-num")
    expect(nums.filter(has_text="préstamos activos").locator("b")).to_have_text("3")
    expect(nums.filter(has_text="libros vencidos").locator("b")).to_have_text("2")
    expect(hoy.locator(".hoy-card", has_text="Pizarrón de la semana")).to_contain_text("Nada anotado")
    tareas.filter(has_text="libros vencidos").get_by_role("button", name="Ver", exact=True).click()
    expect(page.locator("#pageTitle")).to_have_text("Préstamos")
    # Tocar un nombre abre la ficha de ese socio.
    page.evaluate("selectTab('hoy')")
    page.locator(".hoy-socio", has_text="Gómez, Bruno").click()
    expect(page.locator("#fichaView h2")).to_have_text("Bruno Gómez")


def test_el_menu_tiene_seis_lugares_con_iconos(bibliotecaria: Page):
    page = bibliotecaria
    nav = page.locator("#tabs")
    titulos = nav.locator(":scope > button span, :scope > .tab-grupo > .grupo-cab > span:first-child")
    expect(titulos).to_have_text(["Hoy", "Socios", "Préstamos", "Agenda", "Envíos", "Panorama", "Ajustes"])
    expect(nav.locator("svg.mi")).to_have_count(7)
    # Cuotas quedó dentro de Socios; los gráficos, en Panorama.
    socios = nav.locator(".tab-grupo", has=page.locator(".grupo-cab", has_text="Socios"))
    socios.locator(".grupo-cab").click()
    expect(socios.locator("button.sub")).to_have_text(["Buscar", "Cuotas"])


def test_buscador_de_arriba_lleva_a_la_ficha(bibliotecaria: Page):
    page = bibliotecaria
    page.locator("body").click()
    page.keyboard.press("/")                                        # la tecla / lo enfoca
    expect(page.locator("#buscaGlobal")).to_be_focused()
    page.keyboard.type("Pérez")
    page.keyboard.press("Enter")
    expect(page.locator("#pageTitle")).to_have_text("Socios")
    expect(page.locator("#memberQuery")).to_have_value("Pérez")
    expect(page.locator("#tableWrap")).to_contain_text("Ana")


def test_ficha_del_socio_con_cuota_y_mails(bibliotecaria: Page):
    page = bibliotecaria
    page.locator("#buscaGlobal").fill("Pérez")
    page.keyboard.press("Enter")
    page.locator("#tableWrap tbody tr", has_text="Ana").click()
    ficha = page.locator("#fichaView")
    expect(ficha.locator("h2")).to_have_text("Ana Pérez")
    expect(page.locator("#cruceSection")).to_be_hidden()            # la ficha ocupa la pantalla
    expect(ficha.locator(".ficha2-chips")).to_contain_text("1 libro vencido")
    cuota = ficha.locator("#fichaCuota")
    expect(cuota.locator("h3")).to_contain_text("Cuota 20")
    expect(cuota.locator(".ficha2-meses i")).to_have_count(12)
    expect(cuota).to_contain_text("Debe 3 meses")
    expect(ficha.locator(".ficha2-chips")).to_contain_text("Debe 3 meses de cuota")
    expect(ficha.locator("#fichaMails")).to_contain_text("Todavía no le mandamos ningún mail")
    ficha.get_by_role("button", name="Escribirle").click()           # crea un mail con ella elegida
    expect(page.locator("#pageTitle")).to_have_text("Mails")
    expect(page.locator('#a_para [data-elegido="100"]')).to_contain_text("Ana Pérez")
    expect(ficha).to_be_hidden()


def test_la_accion_principal_va_arriba_a_la_derecha(bibliotecaria: Page):
    page = bibliotecaria
    _reserva_hoy()
    for tab, boton in [("pizarron", "#pizNueva"), ("solicitudes", "#solNueva"), ("registro", "#regNuevo"),
                       ("usuarios", "#usrNuevo"), ("agenda", "#agPedir")]:
        page.evaluate(f"selectTab('{tab}')")
        expect(page.locator(f"#pageActions {boton}")).to_be_visible()
        expect(page.locator(f"{boton}")).to_have_count(1)                 # se mueve, no se duplica
    # Al salir, no queda colgado en otra pantalla.
    page.evaluate("selectTab('loans')")
    expect(page.locator("#pageActions > *")).to_have_count(0)
    # Y sigue andando: abre el formulario de una nota nueva.
    page.evaluate("selectTab('pizarron')")
    page.locator("#pageActions #pizNueva").click()
    expect(page.locator("#pizForm")).to_be_visible()


def test_el_pizarron_no_ofrece_verde(bibliotecaria: Page):
    page = bibliotecaria
    token = page.evaluate("localStorage.getItem('token')")
    r = page.request.get("/api/pizarron", headers={"Authorization": f"Bearer {token}"})
    assert "verde" not in r.json()["colores"]


def test_el_calendario_achica_los_dias_sin_nada(bibliotecaria: Page):
    _reserva_hoy()
    page = bibliotecaria
    page.evaluate("selectTab('agenda')")
    expect(page.locator("#agBody .day-sec")).to_have_count(7)
    expect(page.locator("#agBody .day-sec.vacio").first).to_be_visible()


def test_hoy_muestra_los_socios_en_pestanas(bibliotecaria: Page):
    page = bibliotecaria
    box = page.locator("#hoySocios")
    tab = lambda k: box.locator(f'[data-soc="{k}"]')
    expect(tab("activos").locator("b")).to_have_text("3")          # Diego es baja en Koha
    expect(tab("con_libros").locator("b")).to_have_text("3")
    expect(tab("deben_cuota").locator("b")).to_have_text("2")      # Ana y Carla
    expect(tab("deben_libros").locator("b")).to_have_text("2")
    filas = box.locator(".soc-fila")
    expect(filas).to_have_count(3)
    expect(box).not_to_contain_text("Díaz")
    tab("deben_cuota").click()
    expect(filas).to_have_count(2)
    expect(filas.filter(has_text="Pérez, Ana")).to_contain_text("debe")
    box.locator("#hoySocQ").fill("carla")
    expect(filas).to_have_count(1)
    expect(box.locator("#hoySocMail")).to_have_text("Escribirles (0 con email)")   # Carla no tiene mail
    box.locator("#hoySocQ").fill("")
    expect(box.locator("#hoySocMail")).to_have_text("Escribirles (1 con email)")
    # Tocar un socio abre su ficha.
    filas.filter(has_text="Pérez, Ana").click()
    expect(page.locator("#fichaView h2")).to_have_text("Ana Pérez")


def test_escribirles_a_los_que_deben_libros(bibliotecaria: Page):
    page = bibliotecaria
    box = page.locator("#hoySocios")
    box.locator('[data-soc="deben_libros"]').click()
    box.locator("#hoySocMail").click()
    expect(page.locator("#a_nombre")).to_have_value("Socios · Deben libros")
    expect(page.locator('#a_para [data-elegido="100"]')).to_be_visible()     # Ana; Carla no tiene mail
    expect(page.locator('#a_para [data-elegido]')).to_have_count(1)


def test_hoy_avisa_las_notas_sin_resolver(bibliotecaria: Page):
    page = bibliotecaria
    tarea = page.locator(".hoy-tarea", has_text="nota de socio sin resolver")
    expect(tarea).to_contain_text("Pérez, Ana")
    expect(tarea).to_contain_text("Dejó el carnet")
    tarea.get_by_role("button", name="Ver todas").click()
    expect(page.locator("#notasView")).to_be_visible()
    page.evaluate("selectTab('hoy')")
    tarea.locator(".hoy-socio", has_text="Pérez, Ana").click()
    expect(page.locator("#fichaView h2")).to_have_text("Ana Pérez")         # se resuelve en la ficha


def test_en_el_celular_barra_abajo_y_menu_en_mas(bibliotecaria: Page):
    page = bibliotecaria
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    expect(page.locator("#appView")).to_be_visible()
    barra = page.locator("#barraMovil")
    expect(barra).to_be_visible()
    expect(barra.locator("button")).to_have_text(["Hoy", "Socios", "Préstamos", "Agenda", "Más"])
    expect(page.locator(".sidebar")).to_be_hidden()                    # el menú lateral no ocupa la pantalla
    expect(barra.locator('[data-movil="hoy"]')).to_have_class(re.compile(r"\bon\b"))
    barra.locator('[data-movil="loans"]').click()
    expect(page.locator("#pageTitle")).to_have_text("Préstamos")
    # "Más" abre el menú completo; elegir algo lo cierra.
    barra.locator("#barraMas").click()
    expect(page.locator(".sidebar")).to_be_visible()
    page.locator('#tabs button[data-tab="stats"]').click()
    expect(page.locator("#pageTitle")).to_have_text("Panorama")
    expect(page.locator(".sidebar")).to_be_hidden()
