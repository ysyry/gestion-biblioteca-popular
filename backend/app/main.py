"""Punto de entrada de la API + servidor del frontend del POC.

Correr:  uvicorn app.main:app --reload --port 8000
Docs:    http://localhost:8000/docs
App:     http://localhost:8000/
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .api.routes import router
from .config import settings
from .koha.client import KohaError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(
    title="Biblioteca App — Koha (DigiBePé)",
    description="POC: préstamos, vencimientos y socios desde el Koha de la Biblioteca Osvaldo Bayer.",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _anotar_errores(request, call_next):
    """Un error que se le escapa al servidor (500) queda anotado en «Uso y errores»."""
    try:
        return await call_next(request)
    except Exception as exc:
        from . import telemetria
        await asyncio.to_thread(telemetria.error_del_servidor, request.url.path, exc)
        raise


@app.middleware("http")
async def _api_sin_cache(request, call_next):
    """Las respuestas de la API son siempre de este momento: que ningún navegador las guarde.
    Sin esto, Chrome se quedaba con un 410 de "link cerrado" aunque después se reabriera."""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(KohaError)
async def koha_error_handler(_request, exc: KohaError):
    """Traduce errores de Koha a respuestas HTTP claras para el frontend."""
    return JSONResponse(status_code=502, content={"detail": f"Koha: {exc}"})


@app.get("/health", tags=["meta"])
async def health():
    return {"status": "ok", "koha_base_url": settings.koha_base_url}


app.include_router(router)


# ── Precalentar cachés al arrancar (préstamos + cuotas), sin bloquear ──────────
@app.on_event("startup")
async def _warmup_startup():
    import asyncio

    from .api.routes import warmup
    asyncio.create_task(warmup())  # fire-and-forget: el arranque no espera

# ── Frontend del POC (HTML único + estáticos servidos por el mismo backend) ──
_STATIC = Path(__file__).resolve().parent.parent / "static"


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(_STATIC / "index.html")


# Formulario público de registro de actividades: se abre con el link que comparte la
# biblioteca (/registro/<código>). Es una página aparte, sin login y pensada para celular;
# el código se valida en la API, no acá.
@app.get("/registro/{token}", include_in_schema=False)
async def registro_publico(token: str):
    return FileResponse(_STATIC / "registro.html")


@app.get("/logo.png", include_in_schema=False)
async def logo():
    return FileResponse(_STATIC / "logo.png", media_type="image/png")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(_STATIC / "logo.png", media_type="image/png")


# ── Programador: envíos automáticos (diario) y reservas a Google (cada 15 min) ─
# Tolerante: si falta APScheduler o falla, la app igual levanta (sin programador).
try:
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from . import auto_mail, calendario_google

    try:
        from zoneinfo import ZoneInfo
        _tz = ZoneInfo(os.getenv("APP_TZ", "America/Argentina/Buenos_Aires"))
    except Exception:
        _tz = None

    _scheduler = AsyncIOScheduler(timezone=_tz) if _tz else AsyncIOScheduler()
    _hour = int(os.getenv("SCHED_HOUR", "9"))

    @app.on_event("startup")
    async def _start_scheduler():
        _scheduler.add_job(auto_mail.tick, "cron", hour=_hour, minute=0,
                           id="auto_mail_tick", replace_existing=True)
        # Las reservas que Google no aceptó (caído, sin permiso) se reintentan solas.
        _scheduler.add_job(calendario_google.reintentar_pendientes, "interval", minutes=15,
                           id="google_reservas", replace_existing=True)
        # Envíos que quedaron a medias (límite diario de mails, reinicio): siguen solos.
        _scheduler.add_job(auto_mail.reanudar_pendientes, "interval", minutes=15,
                           id="reanudar_envios", replace_existing=True)
        # Los datos de socios (Koha tarda) se mantienen frescos para Mails y Hoy.
        _scheduler.add_job(auto_mail.precargar, "interval", minutes=10,
                           id="precargar_socios", replace_existing=True)
        asyncio.create_task(auto_mail.precargar())
        # Una vez por día, si aparecieron errores nuevos en la app, un mail a quien la mantiene.
        from . import telemetria
        _scheduler.add_job(telemetria.avisar_errores_nuevos, "cron", hour=_hour, minute=5,
                           id="avisar_errores", replace_existing=True)
        _scheduler.start()
        logging.getLogger("main").info(
            "Programador activo (chequeo diario %02d:00, tz=%s).", _hour, _tz or "servidor")
except Exception as exc:  # noqa: BLE001
    logging.getLogger("main").warning("Programador no disponible: %s", exc)
