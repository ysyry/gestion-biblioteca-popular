"""Servicio de envío de mails a socios.

- Plantilla con variables de combinación: {{nombre}}, {{apellido}}, {{carnet}},
  {{email}} y cualquier otra que se pase en `vars`. Cada socio puede además
  sobrescribir su asunto/cuerpo (personalización individual).
- Los mails se envían en HTML (con plantilla de marca: cabecera, color y pie) y
  también en texto plano como respaldo (multipart/alternative).
- Variables que son listas (préstamos vencidos/activos) se pueden pasar como
  bloques HTML por destinatario (`html`) para que lleguen como TABLA en vez de
  un listado de texto interminable.
- Modo `mail_dry_run`: simula sin enviar. `test_to`: manda todo a una dirección.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from .config import settings

logger = logging.getLogger("mail")

_VAR_RE = re.compile(r"{{\s*(\w+)\s*}}")

# Paleta de marca (Manual de Identidad BPOB)
_NAVY, _ORANGE, _MAGENTA, _YELLOW = "#13235B", "#F5821F", "#861E92", "#EEB500"


def render(template: str, variables: dict[str, str]) -> str:
    """Texto plano: reemplaza {{clave}} por su valor; deja intactas las desconocidas."""
    if not template:
        return ""
    return _VAR_RE.sub(lambda m: str(variables.get(m.group(1), m.group(0))), template)


def render_html(template: str, variables: dict, html_blocks: dict | None = None) -> str:
    """HTML: escapa el texto y los saltos de línea, e inyecta bloques HTML (tablas)
    para las claves que estén en `html_blocks` (sin escapar)."""
    html_blocks = html_blocks or {}
    out, last = [], 0
    nl2br = lambda s: html.escape(s).replace("\n", "<br>")
    for m in _VAR_RE.finditer(template or ""):
        out.append(nl2br(template[last:m.start()]))
        k = m.group(1)
        if k in html_blocks:
            out.append(html_blocks[k])
        elif k in variables:
            out.append(nl2br(str(variables[k])))
        else:
            out.append(html.escape(m.group(0)))
        last = m.end()
    out.append(nl2br((template or "")[last:]))
    return "".join(out)


def html_table(headers: list[str], rows: list[list]) -> str:
    """Devuelve una tabla HTML lista para email (estilos inline)."""
    if not rows:
        return '<p style="color:#6b7280;margin:6px 0">— Ninguno —</p>'
    th = "".join(
        f'<th align="left" style="padding:7px 10px;background:#f3eef8;color:{_MAGENTA};'
        f'font-size:12px;text-transform:uppercase;letter-spacing:.03em">{html.escape(c)}</th>'
        for c in headers
    )
    body = ""
    for r in rows:
        tds = "".join(
            f'<td style="padding:7px 10px;border-bottom:1px solid #eef0f3;font-size:13px;'
            f'color:#1f2430">{html.escape(str(c))}</td>' for c in r
        )
        body += f"<tr>{tds}</tr>"
    return ('<table width="100%" cellpadding="0" cellspacing="0" '
            'style="border-collapse:collapse;margin:8px 0;border:1px solid #eef0f3;border-radius:8px;overflow:hidden">'
            f'<tr>{th}</tr>{body}</table>')


# Encabezados unificados de la tabla de libros que ve el socio (mails y automáticos).
LIBROS_HEADERS = ["Libro", "Vencimiento"]


def libros_table(items: list[dict], con_fecha: bool = True) -> str:
    """Tabla HTML unificada de libros para el socio: columnas 'Libro' y 'Vencimiento'.

    `items`: lista de {"titulo": str, "fecha": str}. Fuente única para que el
    compositor de mails y los envíos automáticos muestren exactamente lo mismo.

    `con_fecha=False` deja solo la columna 'Libro'. Se usa para los VENCIDOS: al
    socio se le nombra el libro, no la fecha en que se le pasó.
    """
    if not con_fecha:
        return html_table(["Libro"], [[i.get("titulo") or "(sin título)"] for i in items])
    return html_table(LIBROS_HEADERS,
                      [[i.get("titulo") or "(sin título)", i.get("fecha") or ""] for i in items])


_EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def email_valido(valor: str | None) -> str | None:
    """La primera dirección que sirva de lo cargado en Koha, o None.

    En Koha hay de todo: "No tiene", dos direcciones en el mismo campo… Resend
    rechaza esos envíos (422), así que acá se toma la primera válida o ninguna.
    """
    for parte in re.split(r"[\s,;/]+", (valor or "").strip()):
        if _EMAIL_RE.match(parte):
            return parte
    return None


def wrap_html(inner: str, track_url: str | None = None) -> str:
    return _wrap_html(inner, track_url)


def _wrap_html(inner: str, track_url: str | None = None) -> str:
    """Envuelve el cuerpo en la plantilla de marca (logo + cinta de colores + pie).

    Si viene `track_url`, agrega al final el píxel de 1×1 que registra la apertura
    (ver `tracking.py` por sus límites: imágenes bloqueadas, precarga de Apple, etc.).
    """
    pixel = (f'<img src="{track_url}" width="1" height="1" alt="" '
             'style="display:block;width:1px;height:1px;border:0;opacity:0">') if track_url else ""
    if settings.app_public_url:
        url = settings.app_public_url.rstrip("/")
        # Logo completo a tamaño natural (948x456 ≈ 2:1), sin deformar.
        cabecera = (f'<img src="{url}/logo.png" alt="Biblioteca Popular Osvaldo Bayer" '
                    'width="248" style="display:block;width:248px;max-width:70%;height:auto">')
    else:
        cabecera = (f'<div style="color:{_MAGENTA};font-size:20px;font-weight:bold;line-height:1.2">'
                    'Biblioteca Popular<br>Osvaldo Bayer</div>')
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;background:#f4f5f7;font-family:Arial,Helvetica,sans-serif;color:#1f2430">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7;padding:24px 0"><tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#fff;border-radius:16px;overflow:hidden;box-shadow:0 2px 10px rgba(19,35,91,.08)">
  <tr><td align="center" style="padding:26px 24px 18px">{cabecera}</td></tr>
  <tr><td style="font-size:0;line-height:0">
    <table width="100%" cellpadding="0" cellspacing="0"><tr>
      <td width="34%" style="height:7px;background:{_YELLOW}">&nbsp;</td>
      <td width="33%" style="height:7px;background:{_ORANGE}">&nbsp;</td>
      <td width="33%" style="height:7px;background:{_MAGENTA}">&nbsp;</td>
    </tr></table></td></tr>
  <tr><td style="padding:26px 24px;font-size:15px;line-height:1.6">{inner}</td></tr>
  <tr><td style="padding:16px 24px;background:#faf7fc;color:#6b7280;font-size:12px;border-top:2px solid {_YELLOW}">
    <b style="color:{_MAGENTA}">Biblioteca Popular Osvaldo Bayer</b> · Villa La Angostura, Neuquén<br>
    Mensaje del sistema de gestión de la biblioteca.</td></tr>
</table></td></tr></table>{pixel}</body></html>"""


def _smtp_connect():
    server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
    server.ehlo()
    if settings.smtp_use_tls:
        server.starttls()
        server.ehlo()
    if settings.smtp_user:
        server.login(settings.smtp_user, settings.smtp_password)
    return server


def _build_mime(m: dict) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = m["subject"]
    msg["From"] = m["from"]
    msg["To"] = m["to"]
    if m.get("reply_to"):
        msg["Reply-To"] = m["reply_to"]
    msg.attach(MIMEText(m["plain"], "plain", "utf-8"))
    msg.attach(MIMEText(m["html"], "html", "utf-8"))
    return msg


def _res(m: dict, status: str, detail: str = "") -> dict:
    """Fila de resultado de un envío. `idx` = posición original del destinatario:
    es lo que permite después cruzar quién recibió qué (por email no alcanza,
    porque en modo prueba todos los mails van a la misma dirección)."""
    return {"email": m["to"], "status": status, "detail": detail,
            "idx": m.get("idx"), "nombre": m.get("nombre", "")}


def _send_sync(messages: list[dict]) -> list[dict]:
    """Manda por SMTP. Resiliente: reconecta cada ~90 envíos (Gmail corta sesiones
    largas) y reintenta una vez si la conexión se cae. Nunca lanza: si no puede
    conectar, marca todos como error (para no devolver 500)."""
    results: list[dict] = []
    try:
        server = _smtp_connect()
    except Exception as exc:  # no se pudo conectar/autenticar
        detail = f"No se pudo conectar al servidor de correo: {exc}"
        return [_res(m, "error", detail) for m in messages]

    enviados = 0
    try:
        for m in messages:
            to_addr = m["to"]; msg = _build_mime(m)
            try:
                if enviados and enviados % 90 == 0:   # refrescar conexión
                    try: server.quit()
                    except Exception: pass
                    server = _smtp_connect()
                server.sendmail(msg["From"], [to_addr], msg.as_string())
                results.append(_res(m, "sent")); enviados += 1
            except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, ConnectionError):
                try:  # reconecta y reintenta una vez
                    server = _smtp_connect()
                    server.sendmail(msg["From"], [to_addr], msg.as_string())
                    results.append(_res(m, "sent")); enviados += 1
                except Exception as exc:
                    results.append(_res(m, "error", str(exc)))
            except Exception as exc:   # un destinatario falla, seguimos con el resto
                results.append(_res(m, "error", str(exc)))
    finally:
        try: server.quit()
        except Exception: pass
    return results


# Motivos por los que un mail queda PENDIENTE (no salió, pero se puede mandar después).
LIMITE_DIA, LIMITE_MES, VELOCIDAD = "limite_dia", "limite_mes", "velocidad"
_EXPLICA = {
    LIMITE_DIA: "Se llegó al máximo de mails por día.",
    LIMITE_MES: "Se llegó al máximo de mails por mes.",
    VELOCIDAD: "El servicio de mails estaba ocupado.",
}
_PAUSA = 0.2              # entre mail y mail: unos 5 por segundo (Resend acepta hasta 10)
_REINTENTOS = 4


def motivo_de(detalle: str | None) -> str | None:
    """Si un rechazo es pasajero, cuál es. Entiende también los textos viejos del historial."""
    d = str(detalle or "").lower()
    if "429" not in d:
        return None
    if "monthly_quota" in d or "monthly email" in d:
        return LIMITE_MES
    if "daily_quota" in d or "daily email" in d:
        return LIMITE_DIA
    return VELOCIDAD


def explicar(detalle: str | None) -> str:
    """El motivo en palabras para quien usa la app; lo técnico queda en el registro."""
    d = str(detalle or "")
    motivo = motivo_de(d)
    if motivo:
        return _EXPLICA[motivo]
    if d.startswith("email no válido"):
        return "La dirección de mail está mal escrita. Corregila en Koha."
    if d.startswith("Resend 422"):
        return "El servicio de mails no aceptó la dirección. Revisala en Koha."
    if d.startswith(("Resend 401", "Resend 403")):
        return "El servicio de mails rechazó el envío. Avisale a quien mantiene la app."
    if d.startswith("Resend 5"):
        return "El servicio de mails tuvo un problema."
    return d


def _post_resend(client, payload: dict, headers: dict, m: dict) -> dict:
    """Un mail, con reintentos. La clave de idempotencia evita que un reintento lo duplique."""
    if m.get("clave"):
        headers = {**headers, "Idempotency-Key": m["clave"]}
    duda = False
    for intento in range(_REINTENTOS):
        ultimo = intento == _REINTENTOS - 1
        try:
            r = client.post("https://api.resend.com/emails", json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Resend sin respuesta: %s", exc)
            duda = True
            if not m.get("clave") or ultimo:   # sin clave, reintentar podría mandarlo dos veces
                break
            time.sleep(1 + intento)
            continue
        if r.status_code in (200, 201):
            try:
                msg_id = (r.json() or {}).get("id") or ""
            except Exception:  # noqa: BLE001
                msg_id = ""
            return {**_res(m, "sent"), "provider_id": msg_id}
        detalle = f"Resend {r.status_code}: {r.text[:200]}"
        logger.warning("%s", detalle)
        if r.status_code == 409:              # esa clave ya se usó o está en curso
            duda = True
            if "concurrent" in detalle and not ultimo:
                time.sleep(1 + intento)
                continue
            break
        motivo = motivo_de(detalle)
        if duda and motivo in (LIMITE_DIA, LIMITE_MES):
            break                             # el intento anterior pudo haber salido
        if motivo in (LIMITE_DIA, LIMITE_MES):
            return {**_res(m, "pending", _EXPLICA[motivo]), "motivo": motivo}
        if motivo == VELOCIDAD:
            if ultimo and duda:
                break
            if ultimo:
                return {**_res(m, "pending", _EXPLICA[motivo]), "motivo": motivo}
            try:
                espera = float(r.headers.get("retry-after") or 1 + intento)
            except (TypeError, ValueError):
                espera = 1 + intento
            time.sleep(min(max(espera, 0.5), 10))
            continue
        if r.status_code >= 500:
            duda = True
            if not m.get("clave") or ultimo:
                break
            time.sleep(1 + intento)
            continue
        return _res(m, "error", explicar(detalle))
    return _res(m, "error", "No se pudo confirmar si salió. No se reintenta solo, para no mandarlo dos veces."
                if duda else "No salió.")


def _send_resend(messages: list[dict], on_result=None) -> list[dict]:
    """Manda por la API HTTPS de Resend (funciona en Railway, que bloquea SMTP).

    Va despacio a propósito. Si se llega al límite del día o del mes, FRENA: los que
    faltan quedan pendientes (no se intenta uno por uno).
    """
    import httpx
    results: list[dict] = []
    headers = {"Authorization": f"Bearer {settings.resend_api_key}", "Content-Type": "application/json"}
    corte = None
    with httpx.Client(timeout=30) as client:
        for n, m in enumerate(messages):
            if corte:
                res = {**_res(m, "pending", _EXPLICA[corte]), "motivo": corte}
            else:
                if n:
                    time.sleep(_PAUSA)
                payload = {"from": m["from"], "to": [m["to"]], "subject": m["subject"],
                           "html": m["html"], "text": m["plain"]}
                if m.get("reply_to"):
                    payload["reply_to"] = [m["reply_to"]]
                res = _post_resend(client, payload, headers, m)
                if res.get("motivo") in (LIMITE_DIA, LIMITE_MES):
                    corte = res["motivo"]
            results.append(res)
            if on_result and not corte:
                on_result(res)
    return results


def reply_to_addr(from_addr: str) -> str:
    """Dirección a la que vuelven las respuestas de los socios.

    MAIL_REPLY_TO manda; si no está, el mail de la biblioteca (SMTP_FROM/SMTP_USER)
    cuando no coincide con el remitente. Sin esto, contestar un mail mandado por
    Resend iba al remitente del dominio, que no tiene casilla: la respuesta se perdía.
    """
    rt = (settings.mail_reply_to or "").strip()
    if rt:
        return rt
    casilla = (settings.smtp_from or settings.smtp_user or "").strip()
    return casilla if casilla and casilla.lower() != (from_addr or "").strip().lower() else ""


async def send_campaign(
    subject_tpl: str,
    body_tpl: str,
    recipients: list[dict],
    dry_run: bool,
    test_to: str | None = None,
    reanudable: bool = False,
    on_result=None,
) -> dict:
    """Renderiza y envía la campaña. `recipients` = lista de dicts con:
       email, vars (dict), subject (override|None), body (override|None),
       html (dict opcional var->HTML para listas que llegan como tabla),
       track_url (opcional: píxel de apertura de ese destinatario).

    `reanudable`: quien llama sabe seguir después con los "pending". Si no, un mail que
    quedó pendiente se informa como error (nadie lo retomaría).
    `on_result(res)`: se llama desde otro hilo con cada resultado, para ir guardándolo.

    Los `resultados` vuelven EN EL ORDEN de `recipients` y con su `idx`, para poder
    cruzar después quién recibió qué (lo usa el historial).
    """
    # En modo prueba se manda UNA sola muestra (el primer destinatario), no una por socio.
    if test_to:
        recipients = recipients[:1]
    provider = (settings.mail_provider or "smtp").lower()
    from_addr = (settings.mail_from if provider == "resend" else "") or settings.smtp_from or settings.smtp_user
    from_hdr = formataddr((settings.smtp_from_name, from_addr))
    reply_to = reply_to_addr(from_addr)
    prepared: list[dict] = []
    results: list[dict] = []

    for i, r in enumerate(recipients):
        to_addr = test_to or r.get("email")
        variables = r.get("vars") or {}
        nombre = variables.get("nombre") or ""
        if not to_addr:
            results.append({"email": r.get("email") or "(sin email)", "status": "skipped",
                            "detail": "socio sin email", "nombre": nombre, "idx": i})
            continue
        valido = email_valido(to_addr)
        if not valido:
            results.append({"email": to_addr, "status": "skipped",
                            "detail": f"email no válido: {to_addr}", "nombre": nombre, "idx": i})
            continue
        to_addr = valido
        tpl = r.get("body") or body_tpl
        prepared.append({
            "to": to_addr, "from": from_hdr, "reply_to": reply_to, "idx": i, "nombre": nombre,
            "clave": r.get("clave"),
            "subject": render(r.get("subject") or subject_tpl, variables),
            "plain": render(tpl, variables),
            "html": _wrap_html(render_html(tpl, variables, r.get("html")), r.get("track_url")),
        })

    if dry_run:
        for m in prepared:
            results.append({**_res(m, "simulado", "DRY RUN (no se envió)"),
                            "subject": m["subject"]})
        enviados = 0
    elif provider == "resend":
        if not settings.resend_api_key:
            raise RuntimeError("Falta RESEND_API_KEY.")
        sent_results = await asyncio.to_thread(_send_resend, prepared, on_result)
        results.extend(sent_results)
        enviados = sum(1 for x in sent_results if x["status"] == "sent")
    else:
        if not settings.smtp_host:
            raise RuntimeError("SMTP no configurado (completá SMTP_HOST en .env).")
        sent_results = await asyncio.to_thread(_send_sync, prepared)
        results.extend(sent_results)
        enviados = sum(1 for x in sent_results if x["status"] == "sent")

    if not reanudable:
        for x in results:
            if x["status"] == "pending":
                x["status"] = "error"

    # Devolver en el orden original: los "sin email" se acumulan aparte y si no,
    # aparecerían todos juntos al principio, descolocados respecto de la lista real.
    results.sort(key=lambda x: x.get("idx") if isinstance(x.get("idx"), int) else 0)

    return {
        "dry_run": dry_run,
        "test_to": test_to,
        "total": len(recipients),
        "preparados": len(prepared),
        "enviados": enviados if not dry_run else 0,
        "pendientes": sum(1 for x in results if x["status"] == "pending"),
        "simulados": len(prepared) if dry_run else 0,
        "resultados": results,
    }
