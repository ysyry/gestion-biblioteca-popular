"""Panorama: períodos, comparación y armado de la respuesta (sin Koha)."""
from datetime import date

from app import tendencias

HOY = date(2026, 11, 27)


def test_ventanas():
    v = tendencias.ventanas("anio", HOY)
    assert (v["desde"], v["hasta"], v["ant_desde"], v["ant_hasta"]) == ("2026-01-01", "2026-11-28", "2025-01-01", "2025-11-28")
    v = tendencias.ventanas("12m", HOY)
    assert v["desde"] == "2025-11-28" and v["ant_hasta"] == "2025-11-28" and v["ant_desde"] == "2024-11-28"
    v = tendencias.ventanas("siempre", HOY)
    assert v["ant_desde"] is None
    assert tendencias.ventanas("anio", date(2028, 2, 29))["ant_hasta"] == "2027-03-01"


def test_las_consultas_no_cuentan_bajas():
    sql = tendencias.consultas(tendencias.ventanas("anio", HOY), HOY)
    for k in ("lectores", "nuevos", "mensual_nuevos", "lectura"):
        assert "<> 'B'" in sql[k]


def test_armar():
    v = tendencias.ventanas("anio", HOY)
    filas = {
        "prestamos": [{"act": "3412", "ant": "3160"}], "lectores": [{"act": 246, "ant": 234}],
        "nuevos": [{"act": 38, "ant": 43}],
        "mensual": [{"mes": "2026-11", "prestamos": 70, "lectores": 40}, {"mes": "2025-12", "prestamos": 50, "lectores": 30}],
        "mensual_nuevos": [{"mes": "2026-11", "nuevos": 3}],
        "por_anio": [{"anio": 2025, "prestamos": 3500, "lectores": 300}],
        "estacionalidad": [{"mes": 3, "prestamos": 900}, {"mes": 10, "prestamos": 880}],
        "acervo": [{"total": 12480, "nunca": 4740, "nuevos": 212}],
        "lectura": [
            {"cardnumber": "1", "email": "a@x.com", "ultimo": "2026-10-01 10:00:00"},   # lee
            {"cardnumber": "2", "email": "b@x.com", "ultimo": "2024-05-01"},            # dormido
            {"cardnumber": "3", "email": "No tiene", "ultimo": None},                   # nunca, sin email
            {"cardnumber": "4", "email": "d@x.com", "ultimo": None, "categorycode": "B"},  # baja: no cuenta
        ],
        "mas_pedidos": [{"titulo": "Cometierra", "autor": "Reyes", "prestamos": 37, "ejemplares": 1}],
    }
    r = tendencias.armar("anio", v, filas, HOY)
    assert r["comparable"] and r["kpis"]["prestamos"] == {"act": 3412, "ant": 3160}
    assert r["kpis"]["acervo"] == {"total": 12480, "nunca": 4740, "nuevos": 212}
    assert len(r["mensual"]) == 12 and r["mensual"][-1] == {"mes": "2026-11", "prestamos": 70, "lectores": 40, "nuevos": 3}
    assert r["mensual"][0]["mes"] == "2025-12" and r["mensual"][0]["prestamos"] == 50
    assert r["estacionalidad"][2] == 900 and r["estacionalidad"][0] == 0
    assert r["lectura"] == {"leen": 1, "dormidos": {"total": 1, "con_email": ["2"]}, "nunca": {"total": 1, "con_email": []}}
    assert r["mas_pedidos"][0]["ejemplares"] == 1


def test_desde_siempre_no_compara():
    v = tendencias.ventanas("siempre", HOY)
    r = tendencias.armar("siempre", v, {"prestamos": [{"act": 10, "ant": 0}]}, HOY)
    assert r["comparable"] is False and r["kpis"]["prestamos"]["ant"] is None
