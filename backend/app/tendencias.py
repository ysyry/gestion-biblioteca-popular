"""Panorama: cómo viene la biblioteca en el tiempo (no lo del día: eso está en Hoy).

Un período (este año, últimos 12 meses o desde siempre) y, cuando se puede, la
comparación con el período anterior del mismo largo. Los socios de baja (categoría
B en Koha) no cuentan en nada de lo que habla de socios.

Las consultas a Koha se arman acá (`consultas`) y la respuesta se arma con
`armar`, que no toca Koha: así se prueba sola.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import mail

PERIODOS = {"anio": "Este año", "12m": "Últimos 12 meses", "siempre": "Desde siempre"}
BAJA = "B"


def ventanas(periodo: str, hoy: date) -> dict:
    """Desde/hasta del período y del anterior (mismo largo). Fechas ISO; `hasta` excluido."""
    manana = hoy + timedelta(days=1)
    if periodo == "12m":
        desde = hoy - timedelta(days=365) + timedelta(days=1)
        ant_desde, ant_hasta = desde - timedelta(days=365), desde
    elif periodo == "siempre":
        return {"desde": "2000-01-01", "hasta": manana.isoformat(), "ant_desde": None, "ant_hasta": None}
    else:  # este año contra el mismo tramo del año pasado
        desde = date(hoy.year, 1, 1)
        ant_desde = date(hoy.year - 1, 1, 1)
        try:
            ant_hasta = manana.replace(year=hoy.year - 1)
        except ValueError:              # 29 de febrero
            ant_hasta = date(hoy.year - 1, 3, 1)
    return {"desde": desde.isoformat(), "hasta": manana.isoformat(),
            "ant_desde": ant_desde.isoformat(), "ant_hasta": ant_hasta.isoformat()}


def consultas(v: dict, hoy: date) -> dict:
    """El SQL de cada bloque. Las fechas las arma `ventanas` (nunca vienen del usuario)."""
    d, h = v["desde"], v["hasta"]
    pd, ph = v["ant_desde"] or d, v["ant_hasta"] or d          # sin anterior: ventana vacía
    inicio = min(d, pd)
    hace_12 = (hoy.replace(day=1) - timedelta(days=330)).replace(day=1).isoformat()
    desde_anio = f"{hoy.year - 7}-01-01"
    return {
        "prestamos": f"""SELECT SUM(datetime >= '{d}' AND datetime < '{h}') AS act,
            SUM(datetime >= '{pd}' AND datetime < '{ph}') AS ant
            FROM statistics WHERE type='issue' AND datetime >= '{inicio}'""",
        "lectores": f"""SELECT
            COUNT(DISTINCT CASE WHEN s.datetime >= '{d}' AND s.datetime < '{h}' THEN s.borrowernumber END) AS act,
            COUNT(DISTINCT CASE WHEN s.datetime >= '{pd}' AND s.datetime < '{ph}' THEN s.borrowernumber END) AS ant
            FROM statistics s JOIN borrowers b ON b.borrowernumber = s.borrowernumber
            WHERE s.type='issue' AND s.datetime >= '{inicio}' AND b.categorycode <> '{BAJA}'""",
        "nuevos": f"""SELECT SUM(dateenrolled >= '{d}' AND dateenrolled < '{h}') AS act,
            SUM(dateenrolled >= '{pd}' AND dateenrolled < '{ph}') AS ant
            FROM borrowers WHERE categorycode <> '{BAJA}'""",
        "mensual": f"""SELECT DATE_FORMAT(datetime, '%Y-%m') AS mes, COUNT(*) AS prestamos,
            COUNT(DISTINCT borrowernumber) AS lectores
            FROM statistics WHERE type='issue' AND datetime >= '{hace_12}' GROUP BY mes ORDER BY mes""",
        "mensual_nuevos": f"""SELECT DATE_FORMAT(dateenrolled, '%Y-%m') AS mes, COUNT(*) AS nuevos
            FROM borrowers WHERE categorycode <> '{BAJA}' AND dateenrolled >= '{hace_12}'
            GROUP BY mes ORDER BY mes""",
        "por_anio": f"""SELECT YEAR(datetime) AS anio, COUNT(*) AS prestamos,
            COUNT(DISTINCT borrowernumber) AS lectores
            FROM statistics WHERE type='issue' AND datetime >= '{desde_anio}' GROUP BY anio ORDER BY anio""",
        "estacionalidad": """SELECT MONTH(datetime) AS mes, COUNT(*) AS prestamos
            FROM statistics WHERE type='issue' GROUP BY mes ORDER BY mes""",
        "acervo": f"""SELECT COUNT(*) AS total, SUM(COALESCE(issues, 0) = 0) AS nunca,
            SUM(dateaccessioned >= '{d}' AND dateaccessioned < '{h}') AS nuevos
            FROM items WHERE COALESCE(withdrawn, 0) = 0 AND COALESCE(itemlost, 0) = 0""",
        "lectura": f"""SELECT b.cardnumber, b.surname, b.firstname, b.categorycode,
            COALESCE(NULLIF(TRIM(b.email),''), NULLIF(TRIM(b.emailpro),''), NULLIF(TRIM(b.B_email),'')) AS email,
            u.ultimo
            FROM borrowers b LEFT JOIN (SELECT borrowernumber, MAX(datetime) AS ultimo
              FROM statistics WHERE type='issue' GROUP BY borrowernumber) u
              ON u.borrowernumber = b.borrowernumber
            WHERE b.categorycode <> '{BAJA}'""",
        "mas_pedidos": f"""SELECT bi.title AS titulo, bi.author AS autor, COUNT(*) AS prestamos,
            (SELECT COUNT(*) FROM items i2 WHERE i2.biblionumber = bi.biblionumber
               AND COALESCE(i2.withdrawn, 0) = 0 AND COALESCE(i2.itemlost, 0) = 0) AS ejemplares
            FROM statistics s JOIN items i ON i.itemnumber = s.itemnumber
            JOIN biblio bi ON bi.biblionumber = i.biblionumber
            WHERE s.type='issue' AND s.datetime >= '{d}' AND s.datetime < '{h}'
            GROUP BY bi.biblionumber, bi.title, bi.author ORDER BY prestamos DESC LIMIT 5""",
    }


def _n(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _par(rows, comparable: bool) -> dict:
    r = (rows or [{}])[0] if rows else {}
    return {"act": _n(r.get("act")), "ant": _n(r.get("ant")) if comparable else None}


def _ultimos_12(hoy: date) -> list[str]:
    meses, y, m = [], hoy.year, hoy.month
    for _ in range(12):
        meses.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return meses[::-1]


def armar(periodo: str, v: dict, filas: dict, hoy: date) -> dict:
    """La respuesta de Panorama a partir de lo que contestó Koha (None = no se pudo leer)."""
    comparable = v["ant_desde"] is not None
    mens = {r.get("mes"): r for r in (filas.get("mensual") or []) if r.get("mes")}
    mens_n = {r.get("mes"): r for r in (filas.get("mensual_nuevos") or []) if r.get("mes")}
    mensual = [{"mes": m, "prestamos": _n(mens.get(m, {}).get("prestamos")),
                "lectores": _n(mens.get(m, {}).get("lectores")),
                "nuevos": _n(mens_n.get(m, {}).get("nuevos"))} for m in _ultimos_12(hoy)]

    hace_un_anio = (hoy - timedelta(days=365)).isoformat()
    leen, dormidos, nunca = 0, [], []
    for r in filas.get("lectura") or []:
        if not r.get("cardnumber") or (r.get("categorycode") or "").strip() == BAJA:
            continue
        ultimo = str(r.get("ultimo") or "")[:10]
        if ultimo and ultimo >= hace_un_anio:
            leen += 1
            continue
        socio = {"carnet": str(r["cardnumber"]), "email": mail.email_valido(r.get("email")) or ""}
        (dormidos if ultimo else nunca).append(socio)

    ac = (filas.get("acervo") or [{}])[0] if filas.get("acervo") else {}
    return {
        "periodo": periodo, "periodo_titulo": PERIODOS.get(periodo, periodo),
        "desde": v["desde"], "hasta": v["hasta"], "comparable": comparable,
        "kpis": {"prestamos": _par(filas.get("prestamos"), comparable),
                 "lectores": _par(filas.get("lectores"), comparable),
                 "nuevos": _par(filas.get("nuevos"), comparable),
                 "acervo": {"total": _n(ac.get("total")), "nunca": _n(ac.get("nunca")),
                            "nuevos": _n(ac.get("nuevos"))}},
        "mensual": mensual,
        "por_anio": [{"anio": str(r.get("anio")), "prestamos": _n(r.get("prestamos")),
                      "lectores": _n(r.get("lectores"))} for r in (filas.get("por_anio") or []) if r.get("anio")],
        "estacionalidad": [_n(next((r.get("prestamos") for r in (filas.get("estacionalidad") or [])
                                    if _n(r.get("mes")) == m), 0)) for m in range(1, 13)],
        "lectura": {"leen": leen,
                    "dormidos": {"total": len(dormidos), "con_email": [s["carnet"] for s in dormidos if s["email"]]},
                    "nunca": {"total": len(nunca), "con_email": [s["carnet"] for s in nunca if s["email"]]}},
        "mas_pedidos": [{"titulo": r.get("titulo") or "(sin título)", "autor": r.get("autor") or "",
                         "prestamos": _n(r.get("prestamos")), "ejemplares": _n(r.get("ejemplares"))}
                        for r in (filas.get("mas_pedidos") or [])],
    }
