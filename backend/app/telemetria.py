"""Uso y errores de la app: para encontrar problemas antes de que alguien los avise.

Se guarda ya agrupado (no un evento por fila), en tres claves del almacenamiento:
  · errores  → el mismo problema una sola vez, con cuántas veces pasó, la última vez
               y a quién del equipo le pasó (para poder preguntarle).
  · uso      → por día: qué pantallas se abrieron y qué acciones se hicieron, del
               equipo junto (no por persona), y cuántas personas distintas entraron.
  · lentas   → por día y pantalla: cuántas veces tardó más de 4 s y cuánto.

Nada de socios: a los mensajes se les sacan los emails y los números largos, y las
rutas se guardan sin los identificadores. Todo lo de más de 90 días se borra solo.
"""
from __future__ import annotations

import hashlib
import re
import threading
from datetime import datetime, timedelta, timezone

from . import storage

K_ERRORES, K_USO, K_LENTAS = "telemetria_errores", "telemetria_uso", "telemetria_lentas"
DIAS = 90
MAX_EVENTOS = 60          # por pedido: lo que una pantalla junta en un rato
_lock = threading.Lock()

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_NUMERO_LARGO = re.compile(r"\d{5,}")
_ID_RUTA = re.compile(r"/(?:[0-9a-f]{8,}|\d+)(?=/|$|\?)")


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def limpiar(texto, largo: int = 300) -> str:
    """Sin emails ni números largos (pueden ser datos de alguien), y corto."""
    t = _EMAIL.sub("[email]", str(texto or ""))
    t = _NUMERO_LARGO.sub("#", t)
    return t.strip()[:largo]


def ruta(path: str) -> str:
    """/api/members/123/profile?x=1 → /api/members/…/profile (sin identificadores)."""
    return _ID_RUTA.sub("/…", str(path or "").split("?")[0])[:120]


def firma(origen: str, mensaje: str, donde: str) -> str:
    base = f"{origen}|{re.sub(r'[0-9]+', '#', mensaje)}|{donde}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:12]


def _podar(cfg: dict, campo_fecha, hoy) -> dict:
    limite = (hoy - timedelta(days=DIAS)).date().isoformat()
    return {k: v for k, v in cfg.items() if (campo_fecha(k, v) or "") >= limite}


def registrar(eventos: list, usuario: str = "") -> int:
    """Suma los eventos de una pantalla (o del servidor). Devuelve cuántos tomó."""
    ahora = _ahora()
    dia, iso = ahora.date().isoformat(), ahora.isoformat(timespec="seconds")
    tomados = 0
    with _lock:
        errores = storage.get(K_ERRORES) or {}
        uso = storage.get(K_USO) or {}
        lentas = storage.get(K_LENTAS) or {}
        for e in (eventos or [])[:MAX_EVENTOS]:
            if not isinstance(e, dict):
                continue
            tipo = e.get("tipo")
            if tipo == "error":
                origen = "servidor" if e.get("origen") == "servidor" else "pantalla"
                msg, donde = limpiar(e.get("mensaje")) or "(sin mensaje)", limpiar(e.get("donde"), 40)
                f = firma(origen, msg, donde)
                r = errores.setdefault(f, {"firma": f, "origen": origen, "mensaje": msg, "donde": donde,
                                           "veces": 0, "primera": iso, "usuarios": []})
                r["veces"] += 1
                r["ultima"] = iso
                r["resuelto"] = False                   # si vuelve a pasar, vuelve a aparecer
                r["navegador"] = limpiar(e.get("navegador"), 80)
                r["detalle"] = limpiar(e.get("detalle"), 800)
                if usuario and usuario not in r["usuarios"]:
                    r["usuarios"] = (r["usuarios"] + [usuario])[-6:]
            elif tipo in ("vista", "accion"):
                nombre = limpiar(e.get("nombre"), 40)
                if not nombre:
                    continue
                d = uso.setdefault(dia, {"vistas": {}, "acciones": {}, "personas": []})
                campo = "vistas" if tipo == "vista" else "acciones"
                d[campo][nombre] = d[campo].get(nombre, 0) + 1
                if usuario and usuario not in d["personas"]:
                    d["personas"].append(usuario)
            elif tipo == "lento":
                nombre = limpiar(e.get("nombre"), 40) or ruta(e.get("ruta"))
                try:
                    ms = max(0, int(e.get("ms") or 0))
                except (TypeError, ValueError):
                    continue
                d = lentas.setdefault(dia, {}).setdefault(nombre, {"veces": 0, "total_ms": 0, "max_ms": 0})
                d["veces"] += 1
                d["total_ms"] += ms
                d["max_ms"] = max(d["max_ms"], ms)
            else:
                continue
            tomados += 1
        storage.set(K_ERRORES, _podar(errores, lambda k, v: (v.get("ultima") or "")[:10], ahora))
        storage.set(K_USO, _podar(uso, lambda k, v: k, ahora))
        storage.set(K_LENTAS, _podar(lentas, lambda k, v: k, ahora))
    return tomados


def error_del_servidor(path: str, exc: BaseException, usuario: str = "") -> None:
    """Un error que se le escapó al servidor (un 500): se anota con la ruta."""
    try:
        registrar([{"tipo": "error", "origen": "servidor", "donde": ruta(path),
                    "mensaje": f"{type(exc).__name__}: {exc}"}], usuario)
    except Exception:  # noqa: BLE001  (anotar nunca puede romper la respuesta)
        pass


def resolver(f: str) -> bool:
    with _lock:
        errores = storage.get(K_ERRORES) or {}
        if f not in errores:
            return False
        errores[f]["resuelto"] = True
        storage.set(K_ERRORES, errores)
    return True


def resumen(dias: int = 7) -> dict:
    """Lo que muestra la pantalla «Uso y errores» para los últimos `dias`."""
    ahora = _ahora()
    desde = (ahora - timedelta(days=dias - 1)).date().isoformat()
    hoy = ahora.date().isoformat()
    errores = [e for e in (storage.get(K_ERRORES) or {}).values()
               if not e.get("resuelto") and (e.get("ultima") or "")[:10] >= desde]
    errores.sort(key=lambda e: e.get("ultima") or "", reverse=True)
    for e in errores:
        e["nuevo"] = (e.get("primera") or "")[:10] == hoy
    uso = {k: v for k, v in (storage.get(K_USO) or {}).items() if k >= desde}
    vistas: dict[str, int] = {}
    acciones: dict[str, int] = {}
    personas: set[str] = set()
    for d in uso.values():
        for k, n in d.get("vistas", {}).items():
            vistas[k] = vistas.get(k, 0) + n
        for k, n in d.get("acciones", {}).items():
            acciones[k] = acciones.get(k, 0) + n
        personas.update(d.get("personas", []))
    lentas: dict[str, dict] = {}
    for dia, pantallas in (storage.get(K_LENTAS) or {}).items():
        if dia < desde:
            continue
        for k, v in pantallas.items():
            x = lentas.setdefault(k, {"pantalla": k, "veces": 0, "total_ms": 0, "max_ms": 0})
            x["veces"] += v["veces"]
            x["total_ms"] += v["total_ms"]
            x["max_ms"] = max(x["max_ms"], v["max_ms"])
    lista_lentas = sorted(({**v, "promedio_ms": round(v["total_ms"] / v["veces"]) if v["veces"] else 0}
                           for v in lentas.values()), key=lambda v: -v["veces"])
    return {
        "dias": dias,
        "errores": errores,
        "errores_hoy": sum(1 for e in errores if e["nuevo"]),
        "vistas": sorted(([k, n] for k, n in vistas.items()), key=lambda x: -x[1]),
        "acciones": acciones,
        "personas": len(personas),
        "lentas": lista_lentas,
    }


# ── Aviso diario de errores nuevos ────────────────────────────────────────────
def pendientes_de_avisar() -> list[dict]:
    """Errores sin resolver que todavía no se avisaron (o que volvieron a pasar después)."""
    out = []
    for e in (storage.get(K_ERRORES) or {}).values():
        if e.get("resuelto"):
            continue
        if not e.get("avisado") or (e.get("ultima") or "") > e["avisado"]:
            out.append(e)
    return sorted(out, key=lambda e: e.get("ultima") or "", reverse=True)


def marcar_avisados(firmas: list[str]) -> None:
    iso = _ahora().isoformat(timespec="seconds")
    with _lock:
        errores = storage.get(K_ERRORES) or {}
        for f in firmas:
            if f in errores:
                errores[f]["avisado"] = iso
        storage.set(K_ERRORES, errores)


def texto_del_aviso(errores: list[dict]) -> tuple[str, str]:
    asunto = f"App de la biblioteca: {len(errores)} error{'es' if len(errores) != 1 else ''} para mirar"
    lineas = ["Hola,", "", "En las últimas horas la app registró esto (ya agrupado):", ""]
    for e in errores:
        quien = ", ".join(e.get("usuarios") or []) or "—"
        lineas.append(f"• {e['mensaje']}")
        lineas.append(f"  {e.get('donde') or '—'} · {e.get('origen')} · {e['veces']} vez/veces · "
                      f"última: {(e.get('ultima') or '')[:16].replace('T', ' ')} UTC · le pasó a: {quien}")
        lineas.append("")
    lineas += ["El detalle está en la app: Ajustes → Uso y errores.",
               "Este aviso sale una vez por día y solo si hay algo nuevo."]
    return asunto, "\n".join(lineas)


async def avisar_errores_nuevos() -> dict:
    """Lo corre el programador una vez por día. Sin errores nuevos o sin dirección, no manda nada."""
    from .config import settings
    from . import mail
    a = (settings.errores_mail_a or "").strip()
    errores = pendientes_de_avisar()
    if not a or not errores:
        return {"enviado": False, "errores": len(errores)}
    asunto, cuerpo = texto_del_aviso(errores)
    res = await mail.send_campaign(asunto, cuerpo, [{"email": a, "vars": {}}], dry_run=settings.mail_dry_run)
    ok = bool(res.get("enviados") or res.get("simulados"))
    if ok:
        marcar_avisados([e["firma"] for e in errores])
    return {"enviado": ok, "errores": len(errores)}
