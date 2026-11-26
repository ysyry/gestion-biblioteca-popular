"""Atajo "todos los socios" de Envío de mails: no depende de tener libros en préstamo."""
import pytest
from fastapi.testclient import TestClient

from app import permisos
from app.auth import Sesion, get_current_client, get_current_username, get_session
from app.main import app

BORROWERS = [
    {"cardnumber": "1", "surname": "Paz", "firstname": "Ana", "email": "ana@x.com", "categorycode": "AD"},
    {"cardnumber": "2", "surname": "Sur", "firstname": "Leo", "email": None, "categorycode": "AD"},
    {"cardnumber": "3", "surname": "Baja", "firstname": "Eva", "email": "eva@x.com", "categorycode": "B"},
    {"cardnumber": "4", "surname": "Beca", "firstname": "Ivo", "email": "ivo@x.com", "categorycode": "BEC."},
]


class KohaFalso:
    async def run_sql(self, sql):
        assert "FROM borrowers" in sql
        return BORROWERS


@pytest.fixture
def cliente(store):
    s = Sesion(sid="t", usuario="flor", nombre="Flor", rol="bibliotecaria",
               permisos=permisos.permisos_de("bibliotecaria"))
    app.dependency_overrides[get_session] = lambda: s
    app.dependency_overrides[get_current_username] = lambda: s.usuario
    app.dependency_overrides[get_current_client] = lambda: KohaFalso()
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_todos_los_socios_con_email_menos_las_bajas(cliente):
    r = cliente.get("/api/mail/socios-todos")
    assert r.status_code == 200
    assert [x["cardnumber"] for x in r.json()] == ["1", "4"]
