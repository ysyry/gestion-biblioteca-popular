"""Envíos automáticos de la biblioteca — sistema de reportes configurables.

Hay una LISTA de reportes; cada uno se configura por separado (en tabs en la UI).
Un reporte tiene:
  - tipo: "interno" (un mail a una dirección) o "socios" (uno por socio).
  - contenido combinable: vencidos, activos, deuda de cuota.
  - cada_dias: frecuencia. dias_antes: ventana de los "activos" (los que aún no vencen).
  - asunto / cuerpo / pie propios. Para "socios": lista de excluidos.

Los jobs corren SIN nadie logueado: usan las credenciales de SERVICIO de Koha.
La planilla de cuotas se lee con la cuenta de servicio de Google (módulo cuotas).
El programador (APScheduler) chequea 1 vez por día y dispara según `cada_dias`.
La config se persiste con el módulo storage (Postgres o archivo).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

from . import cache, tracking
from . import cuotas
from . import etiquetas
from . import historial
from . import mail
from . import storage
from .config import settings
from .koha.client import KohaClient
from .koha.reports import KohaRepository

logger = logging.getLogger("auto_mail")

CONFIG_KEY = "auto_mail"
_CONFIG_VER = 2   # versión del esquema; sube 1 por cada migración de datos guardados


def _default_reports() -> list[dict]:
    return [
        {
            "id": "resumen", "nombre": "Resumen interno", "tipo": "interno", "enabled": False,
            "cada_dias": 7, "dias_antes": 7, "to": "", "umbral_atraso": 1,
            "incluir_vencidos": True, "incluir_por_vencer": True, "incluir_cuotas": False, "umbral_cuota": 1,
            "subject": "Resumen de préstamos — Biblioteca Osvaldo Bayer",
            "body": ("Resumen automático al {{fecha}}.\n\n"
                     "VENCIDOS ({{total_vencidos}}):\n{{lista_vencidos}}\n\n"
                     "ACTIVOS (vencen en los próximos {{dias_antes}} días) ({{total_activos}}):\n"
                     "{{lista_activos}}\n\n"
                     "Socios con préstamos vencidos: {{total_socios_deben}}."),
            "footer": "— Sistema de gestión · Biblioteca Popular Osvaldo Bayer",
        },
        {
            "id": "socios", "nombre": "Recordatorio a socios", "tipo": "socios", "enabled": False,
            "cada_dias": 7, "dias_antes": 3,
            "incluir_vencidos": True, "incluir_por_vencer": True, "incluir_cuotas": False,
            "umbral_atraso": 1, "umbral_cuota": 1, "excluidos": [],
            "subject": "Tus préstamos en la Biblioteca Osvaldo Bayer",
            "body": ("Hola {{nombre}},\n\n"
                     "Te recordamos tus préstamos en la Biblioteca Popular Osvaldo Bayer.\n\n"
                     "Vencidos ({{cantidad_vencidos}}):\n{{vencidos}}\n\n"
                     "Activos ({{cantidad_activos}}):\n{{activos}}"),
            "footer": "Te esperamos para renovarlos o devolverlos. ¡Gracias!\nBiblioteca Popular Osvaldo Bayer.",
        },
    ]


# ── Config (lista de reportes) ──────────────────────────────────────────────
def load_config() -> dict:
    data = storage.get(CONFIG_KEY) or {}
    reports = data.get("reports")
    existing = bool(reports)   # True si ya había una config guardada (para migrar datos reales)
    if not reports:
        # Migración del formato viejo (dos jobs fijos) o primer arranque.
        reports = _default_reports()
        if data.get("resumen_interno") or data.get("recordatorio_socios"):
            mapa = {"resumen": "resumen_interno", "socios": "recordatorio_socios"}
            for rep in reports:
                old = data.get(mapa.get(rep["id"], ""), {})
                rep.update({k: v for k, v in old.items() if k in rep})
            existing = True
    cfg = {"reports": reports, "_last_run": data.get("_last_run") or {}, "_ultimo": data.get("_ultimo") or {}}

    # Migraciones de datos guardados (idempotentes, se corren una sola vez por versión).
    ver = data.get("_ver", 0)
    if ver < _CONFIG_VER:
        if existing:                      # cada migración corre una sola vez, en orden
            if ver < 1:
                _migrate_v1(cfg)
            if ver < 2:
                _migrate_v2(cfg)
        cfg["_ver"] = _CONFIG_VER
        _save(cfg)
    else:
        cfg["_ver"] = ver
    return cfg


def _lectura_report(reports: list[dict]) -> dict:
    """Reporte a socios para hacer seguimiento de lectura (listando lo que tienen en préstamo)."""
    base = next(r for r in _default_reports() if r["tipo"] == "socios")
    return {
        **base,
        "id": _new_id(reports),
        "nombre": "Lectura",
        "enabled": False,
        "cada_dias": 30,
        "dias_antes": 90,   # ventana amplia: "en préstamo" abarca todo lo que tienen prestado
        "incluir_vencidos": True,
        "incluir_por_vencer": True,
        "incluir_cuotas": False,
        "subject": "¿Cómo vas con la lectura? — Biblioteca Osvaldo Bayer",
        "body": ("Hola {{nombre}}, este es un mensaje automático para saber cómo vas con la "
                 "lectura. ¿Te está gustando? ¿Te falta poco? Acordate que si no te atrapó "
                 "podés venir a cambiar de autor, de género, de tema. Hay mucho y estamos "
                 "para acompañarte. Escribinos al wp y contanos.\n\n"
                 "Nos aparece que tenés estos libros en préstamo, ¿es correcto?\n"
                 "{{activos}}"),
        "footer": "",
    }


def _migrate_v1(cfg: dict) -> None:
    """v1: renombra 'por vencer' → 'en préstamo' en los reportes existentes y agrega 'Lectura'."""
    swaps = {
        "POR VENCER en los próximos {{dias_antes}} días ({{total_por_vencer}}):":
            "EN PRÉSTAMO (vencen en los próximos {{dias_antes}} días) ({{total_por_vencer}}):",
        "Por vencer ({{cantidad_por_vencer}}):":
            "En préstamo ({{cantidad_por_vencer}}):",
    }
    for r in cfg["reports"]:
        b = r.get("body") or ""
        for old, new in swaps.items():
            b = b.replace(old, new)   # solo cambia si el fragmento exacto está presente
        r["body"] = b
    if not any((r.get("nombre") or "").strip().lower() == "lectura" for r in cfg["reports"]):
        cfg["reports"].append(_lectura_report(cfg["reports"]))


# v2: unifica el vocabulario en "activos". Las variables viejas siguen funcionando
# (están como alias en las vars), pero las plantillas guardadas se reescriben para
# que lo que se lee y lo que se escribe digan lo mismo.
_V2_VARS = {
    "{{por_vencer}}": "{{activos}}",
    "{{cantidad_por_vencer}}": "{{cantidad_activos}}",
    "{{lista_por_vencer}}": "{{lista_activos}}",
    "{{total_por_vencer}}": "{{total_activos}}",
}
_V2_TEXTOS = {
    "EN PRÉSTAMO (vencen en los próximos": "ACTIVOS (vencen en los próximos",
    "En préstamo (": "Activos (",
}


def _migrate_v2(cfg: dict) -> None:
    for r in cfg["reports"]:
        for campo in ("subject", "body", "footer"):
            t = r.get(campo) or ""
            for old, new in {**_V2_TEXTOS, **_V2_VARS}.items():
                t = t.replace(old, new)
            r[campo] = t


def _save(cfg: dict) -> None:
    storage.set(CONFIG_KEY, cfg)


def get_report(rid: str) -> dict | None:
    return next((r for r in load_config()["reports"] if r["id"] == rid), None)


def add_report(tipo: str, nombre: str, modo: str = "repetido", elegidos: list | None = None) -> dict:
    """Un envío nuevo. `modo`: "una_vez" (se manda a mano) o "repetido" (sale solo cada
    tanto; arranca en pausa hasta que alguien lo active). A socios arranca sin grupos en
    "Para" (salvo los `elegidos`): así nadie lo manda sin querer a quien no era."""
    cfg = load_config()
    base = next(r for r in _default_reports() if r["tipo"] == (tipo if tipo in ("interno", "socios") else "interno"))
    rep = {**base, "id": _new_id(cfg["reports"]), "nombre": nombre or base["nombre"], "enabled": False,
           "modo": "una_vez" if modo == "una_vez" else "repetido"}
    if rep["tipo"] == "socios":
        rep.update({"para_todos": False, "incluir_por_vencer": False, "incluir_vencidos": False,
                    "incluir_cuotas": False, "elegidos": [str(x) for x in (elegidos or []) if str(x).strip()],
                    "subject": "", "body": "Hola {{nombre}},\n\n",
                    "footer": "¡Gracias!\nBiblioteca Popular Osvaldo Bayer."})
    cfg["reports"].append(rep)
    _save(cfg)
    return rep


def update_report(rid: str, partial: dict) -> dict:
    cfg = load_config()
    for r in cfg["reports"]:
        if r["id"] == rid:
            r.update({k: v for k, v in partial.items() if k != "id"})
    _save(cfg)
    return cfg


def delete_report(rid: str) -> dict:
    cfg = load_config()
    cfg["reports"] = [r for r in cfg["reports"] if r["id"] != rid]
    cfg["_last_run"].pop(rid, None)
    cfg.setdefault("_ultimo", {}).pop(rid, None)
    _save(cfg)
    return cfg


def _new_id(reports: list[dict]) -> str:
    n = 1
    ids = {r["id"] for r in reports}
    while f"r{n}" in ids:
        n += 1
    return f"r{n}"


def _marcar_envio(rid: str | None) -> None:
    """Cuándo salió de verdad por última vez (a mano o solo): lo muestra la lista."""
    if not rid:
        return
    cfg = load_config()
    cfg.setdefault("_ultimo", {})[rid] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _save(cfg)


def _mark_run(rid: str, when: str) -> None:
    cfg = load_config()
    cfg["_last_run"][rid] = when
    _save(cfg)


# ── Historial de envíos ─────────────────────────────────────────────────────
# El historial vive en `historial.py`, compartido con los envíos manuales de la
# pestaña Mails. Acá quedan solo los atajos que usa el resto del módulo.
def get_history(rep_id: str | None = None, limit: int = 20) -> list[dict]:
    return historial.listar(origen="auto", report_id=rep_id, limit=limit)


# ── Datos (Koha + cuotas, con credenciales de servicio) ─────────────────────
def _norm(x) -> str:
    x = str(x or "").strip()
    return x.lstrip("0") or x


async def _all_loans() -> list[dict]:
    if not settings.koha_user or not settings.koha_password:
        raise RuntimeError("Faltan credenciales de servicio de Koha (KOHA_USER/KOHA_PASSWORD).")
    client = KohaClient(settings.koha_base_url, settings.koha_user, settings.koha_password)
    await client.login()
    try:
        return await KohaRepository(client).loans_contact()
    finally:
        await client.aclose()


BAJA_CATS = {"B"}        # categoría "de baja" en Koha
NO_CUOTA_CATS = {"BEC."}  # becados: no pagan cuota


async def _members_map() -> dict:
    """{carnet_norm: {surname, firstname, email, categorycode}} — contacto + categoría."""
    client = KohaClient(settings.koha_base_url, settings.koha_user, settings.koha_password)
    await client.login()
    try:
        rows = await client.run_sql(
            "SELECT cardnumber, surname, firstname, "
            "COALESCE(NULLIF(TRIM(email),''), NULLIF(TRIM(emailpro),''), NULLIF(TRIM(B_email),'')) AS email, "
            "COALESCE(NULLIF(TRIM(phone),''), NULLIF(TRIM(mobile),'')) AS telefono, "
            "categorycode FROM borrowers")
    finally:
        await client.aclose()
    return {_norm(r["cardnumber"]): r for r in rows if r.get("cardnumber")}


def _cat(members: dict, carnet: str) -> str:
    return (members.get(carnet, {}).get("categorycode") or "").strip()


async def _cuota_map() -> dict:
    if not cuotas.configured():
        return {}
    data = await asyncio.to_thread(cuotas.estado_cuotas, max(cuotas.anios_disponibles()))
    return {_norm(s["matricula"]): s for s in data["socios"] if s.get("matricula")}


def _d(s) -> str:
    """Fecha para mostrar en los mails, en formato argentino DD/MM/AAAA."""
    s = (s or "")[:10]
    try:
        y, m, d = s.split("-")
        return f"{d}/{m}/{y}"
    except ValueError:
        return s


def _dias(row) -> int | None:
    try:
        return int(row.get("dias_atraso"))
    except (TypeError, ValueError):
        return None


def _titulo(l):
    return l.get("title") or l.get("barcode") or "(sin título)"


def _split_loans(rows, dias_antes, umbral_atraso=1):
    venc, porv = [], []
    for r in rows:
        d = _dias(r)
        if d is None:
            continue
        if d >= umbral_atraso and d > 0:
            venc.append(r)
        elif -dias_antes <= d <= 0:
            porv.append(r)
    venc.sort(key=lambda r: -(_dias(r) or 0))
    porv.sort(key=lambda r: (_dias(r) or 0))
    return venc, porv


# ── Reporte INTERNO (a una dirección) ───────────────────────────────────────
async def build_interno(rep: dict) -> dict:
    rows = await _all_loans()
    dias_antes = int(rep.get("dias_antes", 7))
    umbral_atraso = int(rep.get("umbral_atraso", 1))   # vencidos desde N días de atraso
    venc, porv = _split_loans(rows, dias_antes, umbral_atraso)

    def nom(r):
        return f'{r.get("surname","")}, {r.get("firstname","")}'.strip(", ")

    def car(r):
        return r.get("cardnumber") or "—"

    # Ojo: este reporte lo leen las bibliotecarias, no el socio. Acá los vencidos SÍ
    # llevan fecha y días de atraso: es el dato que necesitan para trabajar.
    lista_venc = "\n".join(f"• N° {car(r)} — {nom(r)} — {_titulo(r)} (venció {_d(r.get('date_due'))}, {_dias(r)} días)" for r in venc) or "ninguno"
    lista_act = "\n".join(f"• N° {car(r)} — {nom(r)} — {_titulo(r)} (vence {_d(r.get('date_due'))})" for r in porv) or "ninguno"
    vars = {
        "fecha": _d(date.today().isoformat()),
        "dias_antes": str(dias_antes),
        "total_vencidos": str(len(venc)),
        "total_activos": str(len(porv)),
        "total_socios_deben": str(len({r.get("cardnumber") for r in venc if r.get("cardnumber")})),
        "lista_vencidos": lista_venc,
        "lista_activos": lista_act,
        # Alias del nombre viejo: las plantillas que aún digan "por vencer" siguen andando.
        "total_por_vencer": str(len(porv)), "lista_por_vencer": lista_act,
        "total_deudores_cuota": "0", "lista_cuotas": "ninguno",
    }
    tabla_act = mail.html_table(["N° socio", "Socio", "Libro", "Vencimiento"],
                                [[car(r), nom(r), _titulo(r), _d(r.get("date_due"))] for r in porv])
    html_blocks = {
        "lista_vencidos": mail.html_table(["N° socio", "Socio", "Libro", "Vencimiento", "Atraso"],
                                          [[car(r), nom(r), _titulo(r), _d(r.get("date_due")), f"{_dias(r)} días"] for r in venc]),
        "lista_activos": tabla_act, "lista_por_vencer": tabla_act,
    }
    stats = {"vencidos": len(venc), "por_vencer": len(porv)}

    # Igual que en el de socios: si el mensaje usa {{lista_cuotas}} o {{total_deudores_cuota}},
    # se calcula aunque no esté tildada la casilla (antes salía "ninguno" y 0).
    usa_cuota = bool(etiquetas.usadas(rep.get("subject"), rep.get("body"), rep.get("footer"))
                     & etiquetas.CUOTA_INTERNO)
    if rep.get("incluir_cuotas") or usa_cuota:
        umbral = int(rep.get("umbral_cuota", 1))
        cm = await _cuota_map()
        members = await _members_map()
        # Excluir bajas y becados (no pagan cuota) de la lista de deudores.
        omit = {c for c, m in members.items()
                if (m.get("categorycode") or "").strip() in (BAJA_CATS | NO_CUOTA_CATS)}
        deud = [s for c, s in cm.items() if (s.get("debe", 0) or 0) >= umbral and c not in omit]
        deud.sort(key=lambda s: -s.get("debe", 0))
        vars["total_deudores_cuota"] = str(len(deud))
        vars["lista_cuotas"] = "\n".join(
            f"• {s['apellido']}, {s['nombre']} (mat. {s['matricula']}) — debe {s['debe']}: "
            f"{', '.join(s.get('impagos', []))} · último pago: {etiquetas.cuota_socio(s)['ultimo_mes_pago']}"
            for s in deud) or "ninguno"
        html_blocks["lista_cuotas"] = mail.html_table(
            ["Socio", "Matrícula", "Debe", "Meses", "Último pago"],
            [[f"{s['apellido']}, {s['nombre']}", s["matricula"], f"{s['debe']} mes(es)",
              ", ".join(s.get("impagos", [])), etiquetas.cuota_socio(s)["ultimo_mes_pago"]] for s in deud])
        stats["deudores_cuota"] = len(deud)

    footer = ("\n\n" + rep["footer"]) if rep.get("footer") else ""
    return {
        "to": (rep.get("to") or "").strip() or settings.smtp_from or settings.smtp_user,
        "subject_tpl": rep["subject"], "body_tpl": rep["body"] + footer,
        "vars": vars, "html": html_blocks, "stats": stats,
        "subject": mail.render(rep["subject"], vars),
        "body": mail.render(rep["body"], vars) + footer,
    }


async def run_interno(rep: dict, test_to: str | None = None, run_id: str = "",
                      dry_run: bool = False) -> dict:
    data = await build_interno(rep)
    to = test_to or data["to"]
    if not to:
        raise RuntimeError("No hay dirección destino (configurá 'A qué correo' o SMTP_FROM).")
    recs = [{"email": to, "vars": data["vars"], "subject": None, "body": None, "html": data["html"]}]
    seguimiento = historial.aplicar_seguimiento(recs, run_id) if run_id else False
    res = await mail.send_campaign(
        data["subject_tpl"], data["body_tpl"], recs, dry_run=dry_run, test_to=None,
    )
    return {"sent_to": to, "stats": data["stats"], "result": res,
            "_hist": {"recipients": recs, "subject_tpl": data["subject_tpl"],
                      "body_tpl": data["body_tpl"], "seguimiento": seguimiento}}


# ── Reporte A SOCIOS (uno por socio) ────────────────────────────────────────
# A quién le llega se decide con los grupos de "Para" (y nada más: lo que se escriba
# en el mensaje no cambia la lista):
#   · para_todos          → todos los socios que no están de baja.
#   · incluir_por_vencer  → "Libros al día": tienen algún libro prestado que todavía no venció.
#   · incluir_vencidos    → "Libros vencidos": algún libro con `umbral_atraso` días de atraso o más.
#   · incluir_cuotas      → "Deben cuota": `umbral_cuota` meses o más (becados no cuentan).
#   · elegidos            → socios elegidos a mano, uno por uno (lo que antes era "Escribir").
# Un mismo socio puede entrar por varios motivos: recibe un solo mail.
#   · incluir_pronto      → "Vence pronto": algún libro vence en los próximos `dias_pronto` días.
GRUPOS = ("todos", "al_dia", "pronto", "vencidos", "cuota", "elegido")


def _umbral(rep: dict, campo: str) -> int:
    try:
        return max(int(rep.get(campo, 1) or 1), 1)
    except (TypeError, ValueError):
        return 1


def _necesita_cuota(rep: dict) -> bool:
    """La planilla hace falta si la deuda decide a quién se manda o si el mensaje la nombra."""
    usa = etiquetas.usadas(rep.get("subject"), rep.get("body"), rep.get("footer")) & etiquetas.CUOTA_SOCIO
    return bool(rep.get("incluir_cuotas") or usa)


async def _datos_socios(leer_cuota: bool, estricto: bool = True) -> dict:
    """Préstamos, socios de Koha y (si hace falta) la planilla de cuotas.

    `estricto`: si la planilla falla, corta (lo que pide un envío que la usa). Si no,
    sigue sin ella y lo avisa con `cuota_ok` (lo que pide la pantalla)."""
    rows = await _all_loans()
    by: dict[str, list] = {}
    info: dict[str, dict] = {}
    for r in rows:
        c = r.get("cardnumber")
        if not c:
            continue
        k = _norm(c)
        by.setdefault(k, []).append(r)
        info.setdefault(k, r)
    cm, cuota_ok = {}, False
    if leer_cuota:
        try:
            cm, cuota_ok = await _cuota_map(), True
        except Exception as exc:  # noqa: BLE001
            if estricto:
                raise
            logger.warning("Planilla de cuotas no disponible: %s", exc)
    members = await _members_map()
    return {"by": by, "info": info, "cm": cm, "members": members,
            "cuota_ok": cuota_ok and cuotas.configured()}


def _clasificar(rep: dict, d: dict) -> list[dict]:
    """Cada socio posible (sin bajas) con sus libros, su deuda y por qué recibe este envío."""
    by, info, cm, members = d["by"], d["info"], d["cm"], d["members"]
    todos = bool(rep.get("para_todos"))
    inc_p, inc_v, inc_c = (bool(rep.get("incluir_por_vencer")), bool(rep.get("incluir_vencidos")),
                           bool(rep.get("incluir_cuotas")))
    ua, uc = _umbral(rep, "umbral_atraso"), _umbral(rep, "umbral_cuota")
    inc_pr = bool(rep.get("incluir_pronto"))
    dp = _umbral({"dias_pronto": rep.get("dias_pronto") or 3}, "dias_pronto")   # por defecto, 3 días
    excluidos = {_norm(x) for x in (rep.get("excluidos") or [])}
    elegidos = {_norm(x) for x in (rep.get("elegidos") or []) if str(x or "").strip()}
    claves = (set(members) | set(by) | {c for c, s in cm.items() if (s.get("debe", 0) or 0) > 0}
              | (elegidos & set(members)))
    filas = []
    for c in claves:
        cat = _cat(members, c)
        if cat in BAJA_CATS:                       # no escribir a socios de baja
            continue
        loans = by.get(c, [])
        venc = [l for l in loans if (_dias(l) or 0) > 0]
        aldia = [l for l in loans if (_dias(l) or 0) <= 0]
        pronto = [l for l in aldia if _dias(l) is not None and -dp <= _dias(l) <= 0]
        atraso = max((_dias(l) or 0 for l in venc), default=0)
        s = cm.get(c, {})
        debe = 0 if cat in NO_CUOTA_CATS else int(s.get("debe", 0) or 0)
        grupos = {"todos": c in members, "al_dia": bool(aldia), "pronto": bool(pronto),
                  "vencidos": bool(venc) and atraso >= ua, "cuota": debe >= uc, "elegido": c in elegidos}
        activos = {"todos": todos, "al_dia": inc_p, "pronto": inc_pr, "vencidos": inc_v, "cuota": inc_c, "elegido": True}
        motivos = [g for g in GRUPOS if activos[g] and grupos[g]]
        i, m = info.get(c, {}), members.get(c, {})
        filas.append({
            "c": c, "carnet": i.get("cardnumber") or m.get("cardnumber") or s.get("matricula") or c,
            "nombre": i.get("firstname") or m.get("firstname") or s.get("nombre") or "",
            "apellido": i.get("surname") or m.get("surname") or s.get("apellido") or "",
            "email": mail.email_valido(i.get("email") or m.get("email")),
            "email_cargado": (i.get("email") or m.get("email") or "").strip(),
            "loans": loans, "venc": venc, "aldia": aldia, "pronto": pronto, "atraso": atraso, "debe": debe, "s": s,
            "grupos": grupos, "motivos": motivos, "excluido": c in excluidos,
        })
    filas.sort(key=lambda f: (f["apellido"].lower(), f["nombre"].lower(), f["c"]))
    return filas


def _recipient(f: dict) -> dict:
    """Lo que se le manda a un socio: sus datos y sus libros, como texto y como tabla."""
    venc, aldia, todos = f["venc"], f["aldia"], f["loans"]
    # A los VENCIDOS no se les pone fecha: al socio se le nombra el libro, no cuándo se le pasó.
    lista_venc = "\n".join(f"• {_titulo(l)}" for l in venc) or "ninguno"
    lista_act = "\n".join(f"• {_titulo(l)} (vence {_d(l.get('date_due'))})" for l in aldia) or "ninguno"
    lista_todos = "\n".join(f"• {_titulo(l)} (vence {_d(l.get('date_due'))})" for l in todos) or "ninguno"
    tabla_act = mail.libros_table([{"titulo": _titulo(l), "fecha": _d(l.get("date_due"))} for l in aldia])
    pronto = f.get("pronto") or []
    lista_pronto = "\n".join(f"• {_titulo(l)} (vence {_d(l.get('date_due'))})" for l in pronto) or "ninguno"
    return {
        "email": f["email"],
        "vars": {
            "nombre": f["nombre"], "apellido": f["apellido"], "carnet": f["carnet"], "email": f["email"] or "",
            "vencidos": lista_venc, "activos": lista_act, "prestamos": lista_todos, "pronto": lista_pronto,
            "cantidad_vencidos": str(len(venc)), "cantidad_activos": str(len(aldia)),
            "cantidad_prestamos": str(len(todos)),
            # Alias del nombre viejo: las plantillas que aún digan {{por_vencer}} siguen andando.
            "por_vencer": lista_act, "cantidad_por_vencer": str(len(aldia)),
            **etiquetas.cuota_socio(f["s"] or None),
        },
        "html": {
            "vencidos": mail.libros_table([{"titulo": _titulo(l)} for l in venc], con_fecha=False),
            "activos": tabla_act, "por_vencer": tabla_act,
            "prestamos": mail.libros_table([{"titulo": _titulo(l), "fecha": _d(l.get("date_due"))} for l in todos]),
            "pronto": mail.libros_table([{"titulo": _titulo(l), "fecha": _d(l.get("date_due"))} for l in pronto]),
        },
        "subject": None, "body": None,
        "_carnet": f["carnet"], "_vencidos": len(venc), "_porvencer": len(aldia), "_debe": f["debe"],
        "_motivos": f["motivos"],
    }


def _personalizar(rep: dict, r: dict) -> dict:
    """Si para ese socio se escribió un mensaje propio, va ese (asunto y/o texto)."""
    pers = {_norm(k): v for k, v in (rep.get("personalizados") or {}).items() if isinstance(v, dict)}
    o = pers.get(_norm(r["_carnet"]))
    if o:
        r["subject"] = (o.get("subject") or "").strip() or None
        r["body"] = (o.get("body") or "").strip() or None
    return r


async def _socios_recipients(rep: dict) -> dict:
    filas = _clasificar(rep, await _datos_socios(_necesita_cuota(rep)))
    recipients = [_personalizar(rep, _recipient(f)) for f in filas if f["motivos"] and not f["excluido"]]
    con_email = sum(1 for r in recipients if r["email"])
    return {"recipients": recipients, "con_email": con_email, "sin_email": len(recipients) - con_email}


async def _datos_cacheados(rep: dict, fresco: bool) -> dict:
    """Para la pantalla (no para enviar): así tocar los grupos es ágil."""
    if fresco:
        cache.invalidate("auto_socios_datos")
    # Koha tarda (40 s o más en juntar préstamos y socios): la pantalla usa lo último que
    # se juntó, aunque tenga unos minutos, y lo renueva por detrás. Se precarga al arrancar
    # y cada 10 minutos (`precargar`). Al ENVIAR se vuelve a leer todo en el momento.
    return await cache.cached("auto_socios_datos", 600, lambda: _datos_socios(True, estricto=False), swr=True)


async def precargar() -> None:
    """Junta los datos de socios en segundo plano, sin borrar los anteriores mientras tanto."""
    try:
        cache.put("auto_socios_datos", await _datos_socios(True, estricto=False))
        logger.info("Datos de socios precargados para Mails y Hoy.")
    except Exception as exc:  # noqa: BLE001
        logger.warning("No se pudieron precargar los datos de socios: %s", exc)


def _es_baja(c: str, members: dict, cm: dict) -> bool:
    """De baja en Koha (categoría B) o marcado como baja en la planilla de cuotas."""
    return _cat(members, c) in BAJA_CATS or "baja" in (cm.get(c, {}).get("categoria") or "").lower()


async def resumen_socios(fresco: bool = False) -> dict:
    """Los socios en cuatro grupos, para la pantalla Hoy:
      · activos      → están en la planilla de cuotas del año y no son baja.
      · con_libros   → tienen algún libro prestado.
      · deben_cuota  → deben 1 mes o más según la planilla (becados no cuentan).
      · deben_libros → tienen algún libro vencido.
    """
    d = await _datos_cacheados({}, fresco)
    by, info, cm, members = d["by"], d["info"], d["cm"], d["members"]

    def fila(c: str) -> dict:
        m, i, s = members.get(c, {}), info.get(c, {}), cm.get(c, {})
        loans = by.get(c, [])
        venc = [l for l in loans if (_dias(l) or 0) > 0]
        debe = 0 if _cat(members, c) in NO_CUOTA_CATS else int(s.get("debe", 0) or 0)
        return {
            "carnet": i.get("cardnumber") or m.get("cardnumber") or s.get("matricula") or c,
            "apellido": i.get("surname") or m.get("surname") or s.get("apellido") or "",
            "nombre": i.get("firstname") or m.get("firstname") or s.get("nombre") or "",
            "email": mail.email_valido(i.get("email") or m.get("email")) or "",
            "email_cargado": (i.get("email") or m.get("email") or "").strip(),
            "telefono": m.get("telefono") or m.get("phone") or i.get("phone") or "",
            "categoria": s.get("categoria") or "", "en_planilla": bool(s),
            "libros": len(loans), "vencidos": len(venc),
            "atraso": max((_dias(l) or 0 for l in venc), default=0), "debe": debe,
        }

    vivos = lambda cs: [c for c in cs if not _es_baja(c, members, cm)]
    filas = {c: fila(c) for c in set(vivos(cm)) | set(vivos(by))}
    orden = lambda cs: sorted(cs, key=lambda c: (filas[c]["apellido"].lower(), filas[c]["nombre"].lower(), c))
    grupos = {
        "activos": orden(vivos(cm)),
        "con_libros": orden(vivos(by)),
        "deben_cuota": orden([c for c in vivos(cm) if filas[c]["debe"] >= 1]),
        "deben_libros": orden([c for c in vivos(by) if filas[c]["vencidos"]]),
        # Activos o con libros, sin un email que sirva: no les llega ningún mail.
        "email_mal": orden([c for c in filas if not filas[c]["email"]]),
    }
    return {"grupos": grupos, "socios": filas, "cuota_disponible": d["cuota_ok"]}


async def audiencia(rep: dict, fresco: bool = False) -> dict:
    """A quiénes les llega este envío y por qué, socio por socio (lo que muestra el panel
    "¿Quiénes lo reciben?"). Usa la misma clasificación que el envío de verdad."""
    d = await _datos_cacheados(rep, fresco)
    filas = _clasificar(rep, d)
    pers = {_norm(k) for k, v in (rep.get("personalizados") or {}).items() if v}
    socios = [{
        "carnet": f["carnet"], "nombre": f["nombre"], "apellido": f["apellido"],
        "email": f["email"] or "", "email_cargado": f["email_cargado"],
        "al_dia": len(f["aldia"]), "vencidos": len(f["venc"]), "atraso": f["atraso"], "debe": f["debe"],
        "pronto": len(f["pronto"]),
        "pronto_vence": min((str(l.get("date_due") or "")[:10] for l in f["pronto"]), default=""),
        "grupos": f["grupos"], "motivos": f["motivos"], "excluido": f["excluido"],
        "personalizado": f["c"] in pers,
        "recibe": bool(f["motivos"]) and not f["excluido"] and bool(f["email"]),
    } for f in filas]
    con_email = [x for x in socios if x["email"]]
    return {
        "socios": socios,
        "con_email": len(con_email),
        "recibe": sum(1 for x in socios if x["recibe"]),
        "sin_email": sum(1 for x in socios if x["motivos"] and not x["excluido"] and not x["email"]),
        "excluidos": sum(1 for x in socios if x["motivos"] and x["excluido"]),
        # Cuántos socios CON email hay en cada grupo (aunque el grupo no esté elegido).
        "grupos": {g: sum(1 for x in con_email if x["grupos"][g]) for g in GRUPOS},
        "cuota_disponible": d["cuota_ok"],
    }


def _body_tpl(rep: dict) -> str:
    return rep["body"] + (("\n\n" + rep["footer"]) if rep.get("footer") else "")


async def build_socios(rep: dict, carnet: str | None = None) -> dict:
    """Vista previa. Con `carnet`, la muestra es la de ese socio (aunque hoy no le toque)."""
    filas = _clasificar(rep, await _datos_socios(_necesita_cuota(rep)))
    recs = [_personalizar(rep, _recipient(f)) for f in filas if f["motivos"] and not f["excluido"]]
    elegido = None
    if carnet:
        f = next((f for f in filas if f["c"] == _norm(carnet)), None)
        elegido = _personalizar(rep, _recipient(f)) if f else None
    r0 = elegido or (recs[0] if recs else None)
    sample = None
    if r0:
        tpl = r0["body"] or _body_tpl(rep)
        sample = {"subject": mail.render(r0["subject"] or rep["subject"], r0["vars"]),
                  "body": mail.render(tpl, r0["vars"]), "email": r0["email"],
                  "nombre": r0["vars"]["nombre"], "apellido": r0["vars"]["apellido"],
                  "carnet": r0["_carnet"], "motivos": r0["_motivos"], "personalizado": bool(r0["body"] or r0["subject"]),
                  "html": mail.wrap_html(mail.render_html(tpl, r0["vars"], r0["html"]))}
    con_email = sum(1 for r in recs if r["email"])
    destinatarios = [{"carnet": r["_carnet"], "nombre": r["vars"]["nombre"], "apellido": r["vars"]["apellido"],
                      "email": r["email"] or "", "vencidos": r["_vencidos"], "por_vencer": r["_porvencer"],
                      "debe": r["_debe"], "motivos": r["_motivos"]} for r in recs]
    return {"total": len(recs), "con_email": con_email, "sin_email": len(recs) - con_email,
            "sample": sample, "destinatarios": destinatarios}


# ── Envíos que no terminaron de salir ──────────────────────────────────────
# Un envío a socios se guarda ANTES de empezar, con todos "pendientes", y se va
# actualizando: si se llega al límite de mails o la app se reinicia, se sabe a quién
# le falta y `reanudar` sigue solo con esos. A quien ya le salió no se le repite.
class EnvioEnCurso(RuntimeError):
    pass


_ENVIANDO = asyncio.Lock()
_PARA = ("para_todos", "incluir_por_vencer", "incluir_pronto", "dias_pronto", "incluir_vencidos",
         "umbral_atraso", "incluir_cuotas", "umbral_cuota", "elegidos", "excluidos")
_DIAS_SOLO = 10              # pasado esto ya no sigue solo: lo decide una persona
_HORA_DESDE, _HORA_HASTA = 9, 20
_LIMITES = (mail.LIMITE_DIA, mail.LIMITE_MES)


def _ahora_ar() -> datetime:
    return datetime.now(timezone(timedelta(hours=-3)))


def _proximo_intento(ahora: datetime) -> str:
    """El límite diario se renueva a medianoche UTC (21 h acá): se sigue a las 9 del día siguiente."""
    d = (ahora + timedelta(days=1)).replace(hour=_HORA_DESDE, minute=0, second=0, microsecond=0)
    return d.isoformat(timespec="seconds")


def _guardador(run_id: str, posicion=lambda i: i):
    """Va guardando los resultados de a 10 mientras se manda. Corre en el hilo del envío."""
    cola: dict[int, dict] = {}

    def guardar(forzar: bool = True) -> None:
        if not cola or (not forzar and len(cola) < 10):
            return
        try:
            historial.actualizar(run_id, dict(cola))
            cola.clear()
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo guardar el avance del envío: %s", exc)

    def on_result(res: dict) -> None:
        if res.get("status") != "pending":
            cola[posicion(res["idx"])] = {"status": res["status"], "detail": res.get("detail", "")}
            guardar(False)

    return on_result, guardar


def _cierre(resumen_pend: int, motivos: set) -> dict:
    """Los datos del envío al terminar una tanda."""
    if not resumen_pend:
        return {"reanudar_desde": None, "motivo_pendiente": None}
    limite = next((m for m in _LIMITES if m in motivos), None)
    return {"reanudar_desde": _proximo_intento(_ahora_ar()) if limite else None,
            "motivo_pendiente": limite or mail.VELOCIDAD}


async def reanudar(run_id: str) -> dict:
    """Sigue un envío: se lo manda solo a los pendientes, con sus datos de este momento."""
    if _ENVIANDO.locked():
        raise EnvioEnCurso("Hay un envío saliendo en este momento. Esperá a que termine.")
    async with _ENVIANDO:
        run = historial.crudo(run_id)
        if not run:
            raise ValueError("Ese envío ya no está en el historial.")
        dests = run.get("destinatarios") or []
        faltan = [i for i, d in enumerate(dests) if d.get("status") == "pending"]
        if not faltan:
            return {"enviados": 0, "pendientes": 0}
        rep = get_report(run.get("report_id")) or {}
        para = {**(run.get("para") or {k: rep.get(k) for k in _PARA})}
        # Si después sacaron a alguien de la lista, se respeta.
        para["excluidos"] = list(para.get("excluidos") or []) + list(rep.get("excluidos") or [])
        usa_cuota = etiquetas.usadas(run.get("subject_tpl"), run.get("body_tpl"),
                                     *[d.get("body") for d in dests]) & etiquetas.CUOTA_SOCIO
        filas = {_norm(f["carnet"]): f for f in _clasificar(
            para, await _datos_socios(bool(usa_cuota or para.get("incluir_cuotas"))))}
        recs, pos, cambios = [], [], {}
        for i in faltan:
            d = dests[i]
            f = filas.get(_norm(d.get("carnet")))
            if not f or f["excluido"] or not f["motivos"]:
                cambios[i] = {"status": "omitido", "detail": "Se dio de baja antes de mandárselo." if not f
                              else "Ya no corresponde mandárselo." if not f["excluido"] else "Lo sacaron de la lista."}
                continue
            r = _recipient(f)
            r.update(subject=d.get("subject"), body=d.get("body"),
                     clave=f"{run_id}-{i}-{int(d.get('intentos') or 0)}")
            if run.get("seguimiento"):
                r["track_url"] = tracking.pixel_url(run_id, i)
            recs.append(r)
            pos.append(i)
            cambios[i] = {"email": r["email"] or "", "vars": {k: historial._clip(v) for k, v in r["vars"].items()}}
        historial.actualizar(run_id, cambios)
        on_result, guardar = _guardador(run_id, lambda i: pos[i])
        res = await mail.send_campaign(run.get("subject_tpl") or "", run.get("body_tpl") or "", recs,
                                       dry_run=False, reanudable=True, on_result=on_result)
        guardar()
        final, motivos = {}, set()
        for x in res["resultados"]:
            i = pos[x["idx"]]
            final[i] = {"status": x["status"], "detail": x.get("detail", ""), "motivo": x.get("motivo")}
            if x["status"] == "pending":
                motivos.add(x.get("motivo"))
                final[i]["intentos"] = int(dests[i].get("intentos") or 0) + 1
        fin = {"completado": historial._now()} if not res["pendientes"] else {}
        historial.actualizar(run_id, final, **_cierre(res["pendientes"], motivos), **fin)
        return {"enviados": res["enviados"], "pendientes": res["pendientes"],
                "omitidos": sum(1 for c in cambios.values() if c.get("status") == "omitido")}


def cancelar_pendientes(run_id: str) -> int:
    """Decidieron no mandárselo a los que faltan."""
    if _ENVIANDO.locked():
        raise EnvioEnCurso("Hay un envío saliendo en este momento. Esperá a que termine.")
    run = historial.crudo(run_id)
    if not run:
        raise ValueError("Ese envío ya no está en el historial.")
    cambios = {i: {"status": "omitido", "detail": "Se decidió no mandárselo."}
               for i, d in enumerate(run.get("destinatarios") or []) if d.get("status") == "pending"}
    historial.actualizar(run_id, cambios, reanudar_desde=None, motivo_pendiente=None)
    return len(cambios)


async def reanudar_pendientes() -> None:
    """Lo corre el programador: sigue los envíos que quedaron a medias, en horario razonable."""
    ahora = _ahora_ar()
    # Solo con Resend: tiene la protección contra repetidos que hace seguro retomar sin nadie mirando.
    if (settings.mail_provider or "").lower() != "resend":
        return
    if settings.mail_dry_run or _ENVIANDO.locked() or not (_HORA_DESDE <= ahora.hour < _HORA_HASTA):
        return
    for h in historial.con_pendientes():
        try:
            if (ahora - datetime.fromisoformat(h["ts"])).days >= _DIAS_SOLO:
                continue
            if h.get("reanudar_desde") and datetime.fromisoformat(h["reanudar_desde"]) > ahora:
                continue
            r = await reanudar(h["run_id"])
            logger.info("Envío «%s» retomado: %s", h.get("titulo"), r)
            if r["pendientes"]:
                return                     # sigue el límite: no insistir con los demás
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo retomar el envío %s: %s", h.get("run_id"), exc)


async def run_socios(rep: dict, test_to: str | None = None, run_id: str = "",
                     dry_run: bool = False, comun: dict | None = None) -> dict:
    data = await _socios_recipients(rep)
    recs = data["recipients"]
    if test_to:
        recs = recs[:1]   # prueba: una sola muestra
    body_tpl = _body_tpl(rep)
    seguimiento = historial.aplicar_seguimiento(recs, run_id) if run_id else False
    real = bool(comun) and not test_to and not dry_run
    if real:
        # Queda anotado antes de empezar: si algo lo corta, se sabe a quién le falta.
        dests = historial.destinatarios(recs, [])
        for i, (d, r) in enumerate(zip(dests, recs)):
            d["status"] = "pending" if r.get("email") else "skipped"
            d["detail"] = "" if r.get("email") else "socio sin email"
            r["clave"] = f"{run_id}-{i}-0"
        historial.save_run(**comun, subject_tpl=rep["subject"], body_tpl=body_tpl, dests=dests,
                           seguimiento=seguimiento, para={k: rep.get(k) for k in _PARA})
        on_result, guardar = _guardador(run_id)
        res = await mail.send_campaign(rep["subject"], body_tpl, recs, dry_run=False, test_to=None,
                                       reanudable=True, on_result=on_result)
        guardar()
    else:
        res = await mail.send_campaign(rep["subject"], body_tpl, recs, dry_run=dry_run, test_to=test_to)
    # Completa el nombre en cada resultado (para el historial "a quién se envió").
    for x in res.get("resultados", []):
        i = x.get("idx")
        if not x.get("nombre") and isinstance(i, int) and 0 <= i < len(recs):
            x["nombre"] = (recs[i].get("vars") or {}).get("nombre", "")
    if real:
        final, motivos = {}, set()
        for x in res.get("resultados", []):
            final[x["idx"]] = {"status": x["status"], "detail": x.get("detail", ""), "motivo": x.get("motivo")}
            if x["status"] == "pending":
                motivos.add(x.get("motivo"))
                final[x["idx"]]["intentos"] = 1
        h = historial.actualizar(run_id, final, **_cierre(res.get("pendientes", 0), motivos)) or {}
        res["reanudar_desde"] = h.get("reanudar_desde")
    return {"stats": {"socios": len(data["recipients"]), "con_email": data["con_email"],
                      "sin_email": data["sin_email"], "prueba": bool(test_to)}, "result": res,
            "_hist": {"recipients": recs, "subject_tpl": rep["subject"],
                      "body_tpl": body_tpl, "seguimiento": seguimiento, "guardado": real}}


# ── Dispatch ────────────────────────────────────────────────────────────────
async def preview_report(rep: dict, carnet: str | None = None) -> dict:
    if rep["tipo"] == "interno":
        d = await build_interno(rep)
        d["html_mail"] = mail.wrap_html(mail.render_html(d["body_tpl"], d["vars"], d["html"]))
        return d
    return await build_socios(rep, carnet)


async def run_report(rep: dict, test_to: str | None = None, trigger: str = "manual",
                     usuario: str = "", dry_run: bool | None = None, _retenido: bool = False) -> dict:
    """Ejecuta el reporte y deja constancia en el historial (también si falla).

    `dry_run=None` toma el valor de MAIL_DRY_RUN, igual que la pestaña Mails:
    en true simula el envío y no manda nada de verdad.
    """
    real_socios = rep["tipo"] == "socios" and not test_to and not (
        settings.mail_dry_run if dry_run is None else bool(dry_run))
    if real_socios and not _retenido:
        if _ENVIANDO.locked():
            raise EnvioEnCurso("Hay un envío saliendo en este momento. Esperá a que termine.")
        async with _ENVIANDO:
            return await run_report(rep, test_to, trigger, usuario, dry_run, _retenido=True)
    if real_socios:
        falta = historial.con_pendientes(rep.get("id"))
        if falta:
            raise EnvioEnCurso(f"Este envío todavía no terminó: faltan {falta[0]['pendientes']}. "
                               "Mandalo a los que faltan, o elegí no mandarles, antes de empezar uno nuevo.")
    run_id = historial.new_run_id()
    trig = "prueba" if test_to else trigger
    dry = settings.mail_dry_run if dry_run is None else bool(dry_run)
    comun = {"run_id": run_id, "origen": "auto", "titulo": rep.get("nombre") or "",
             "report_id": rep.get("id"), "tipo": rep.get("tipo"), "trigger": trig,
             "usuario": usuario, "test_to": test_to, "dry_run": dry}
    try:
        out = await (run_interno(rep, test_to, run_id, dry) if rep["tipo"] == "interno"
                     else run_socios(rep, test_to, run_id, dry, comun))
    except Exception as exc:
        # Si ya estaba anotado, no se toca a los pendientes: se marca el motivo y se retoma.
        if historial.crudo(run_id):
            historial.actualizar(run_id, error=str(exc))
            raise
        historial.record(**comun, subject_tpl=rep.get("subject", ""), body_tpl=rep.get("body", ""),
                         dests=[], ok=False, error=str(exc))
        raise
    h = out.pop("_hist")
    if not test_to and not dry:
        _marcar_envio(rep.get("id"))
    if not h.get("guardado"):
        historial.record(**comun, subject_tpl=h["subject_tpl"], body_tpl=h["body_tpl"],
                         dests=historial.destinatarios(h["recipients"], out["result"].get("resultados", [])),
                         seguimiento=h["seguimiento"])
    out["run_id"] = run_id
    return out


# ── Programador (chequeo diario) ────────────────────────────────────────────
async def tick() -> None:
    cfg = load_config()
    today = date.today()
    for rep in cfg["reports"]:
        if not rep.get("enabled") or rep.get("modo") == "una_vez":
            continue
        last = cfg["_last_run"].get(rep["id"])
        if last:
            try:
                if (today - date.fromisoformat(last)).days < int(rep["cada_dias"]):
                    continue
            except ValueError:
                pass
        try:
            await run_report(rep, trigger="auto")
            _mark_run(rep["id"], today.isoformat())
            logger.info("Reporte automático '%s' ejecutado.", rep.get("nombre"))
        except Exception as exc:  # noqa: BLE001
            logger.error("Reporte '%s' falló: %s", rep.get("nombre"), exc)
