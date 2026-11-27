"""Configuración de la app, cargada desde variables de entorno / .env."""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _load_dotenv_to_environ() -> None:
    """Vuelca el .env (si existe) a os.environ sin pisar variables ya definidas.

    Necesario para la config dinámica que se lee con os.getenv (ej. CALENDAR_*_URL).
    En producción (Railway) no hay .env y las variables ya están en el entorno real,
    así que setdefault no las toca.
    """
    p = Path(__file__).resolve().parent.parent / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv_to_environ()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Koha (datos reales)
    koha_base_url: str = "http://3169.bepe.ar:8080"
    # Credenciales SOLO para scripts/probe_koha.py (la app usa las de cada bibliotecaria).
    koha_user: str = ""
    koha_password: str = ""

    # IDs de reportes guardados en Koha (None hasta que se creen)
    report_member_search_id: int | None = None
    report_member_loans_id: int | None = None
    report_loans_active_id: int | None = None
    report_loans_overdue_id: int | None = None
    report_member_profile_id: int | None = None
    report_member_account_id: int | None = None
    report_member_history_id: int | None = None
    report_loans_contact_id: int | None = None

    # Auth de la app (las bibliotecarias entran con sus credenciales de Koha;
    # esta clave solo firma el token de sesión que emite la app).
    app_secret_key: str = "dev-insecure-secret"
    app_token_expire_minutes: int = 480
    # URL pública de la app (para mostrar el logo en los mails). Ej: https://...up.railway.app
    app_public_url: str = ""

    # CORS
    cors_origins: str = "http://localhost:5173"

    # ── Envío de mails ──────────────────────────────────────────────────────
    # Proveedor: "smtp" (Gmail, local) o "resend" (API HTTPS, funciona en Railway).
    mail_provider: str = "smtp"
    resend_api_key: str = ""
    mail_from: str = ""               # remitente para Resend (ej: biblioteca@bibliotecabayer.org.ar)
    # SMTP (local / Gmail)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""               # remitente (ej: biblioteca@dominio.org)
    smtp_from_name: str = "Biblioteca Popular Osvaldo Bayer"
    # A dónde llegan las respuestas de los socios (Reply-To). Si queda vacío se usa
    # SMTP_FROM/SMTP_USER cuando es distinto del remitente (ej: el remitente de Resend
    # no tiene casilla y las respuestas se perdían).
    mail_reply_to: str = ""
    # A quién le llega el aviso diario de errores nuevos de la app ("Uso y errores").
    # Vacío = no se manda.
    errores_mail_a: str = ""
    smtp_use_tls: bool = True         # STARTTLS (puerto 587)
    # Seguridad: si está en True, NO envía de verdad (simula). Pasar a False para enviar.
    mail_dry_run: bool = True

    # ── ARCA (ex-AFIP) · Factura Electrónica ────────────────────────────────
    # Emisión de Factura C (entidad exenta) vía WSFEv1. La clave y el certificado
    # son secretos: van en backend/credentials/ (gitignoreado), NUNCA al repo.
    arca_enabled: bool = False        # habilita el módulo de facturación
    arca_prod: bool = False           # False = homologación (pruebas), True = producción
    arca_cuit: str = ""               # CUIT del emisor (ej: 30675834306)
    arca_pto_vta: int = 0             # punto de venta habilitado (ej: 2); 0 = sin configurar
    # Rutas al certificado (.crt/.pem) y la clave privada (.key). Si quedan vacías,
    # se asume credentials/arca_{homo|prod}.crt y credentials/arca_{homo|prod}.key.
    arca_cert_path: str = ""
    arca_key_path: str = ""

    @field_validator(
        "report_member_search_id",
        "report_member_loans_id",
        "report_loans_active_id",
        "report_loans_overdue_id",
        "report_member_profile_id",
        "report_member_account_id",
        "report_member_history_id",
        "report_loans_contact_id",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, v):
        """Un REPORT_*_ID vacío en .env vale como 'no configurado' (None)."""
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return None
        return v

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
