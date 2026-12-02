"""Public organization pages and durable post-provisioning WhatsApp links."""

import json
import re
from html import escape
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.business_prefill import business_setup

ENTRYPOINT = "public_business_short_link"
router = APIRouter()
SCHEMA = """
CREATE TABLE IF NOT EXISTS public_business_pages (
    session_id uuid PRIMARY KEY REFERENCES onboarding_sessions(session_id) ON DELETE CASCADE,
    slug text NOT NULL UNIQUE,
    name text NOT NULL,
    description text NOT NULL,
    destination text,
    disabled boolean NOT NULL DEFAULT false,
    queue_id bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
"""


def whatsapp_link(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.username or url.password or url.port:
            return None
        if url.hostname == "wa.me" and re.fullmatch(r"/(?:message/)?[A-Za-z0-9]+", url.path):
            return value
        if url.hostname == "api.whatsapp.com" and re.fullmatch(r"/message/[A-Za-z0-9]+", url.path):
            return value
    except ValueError:
        pass
    return None


class PublicBusinessPages:
    def __init__(self, pool, vault, meta, public_base_url):
        self.pool, self.vault, self.meta = pool, vault, meta
        self.public_base_url = public_base_url.rstrip("/")

    async def setup(self, session):
        setup = business_setup(session)
        business = setup.get("business", {})
        if business.get("website") or not business.get("name"):
            return setup
        stem = (
            re.sub(r"[^a-z0-9]+", "-", business["name"].lower()).strip("-")[:60] or "organization"
        )
        slug = f"{stem}-{uuid4().hex[:12]}"
        slug = await self.pool.fetchval(
            "INSERT INTO public_business_pages(session_id,slug,name,description) "
            "VALUES($1,$2,$3,$4) "
            "ON CONFLICT(session_id) DO UPDATE SET name=EXCLUDED.name, "
            "description=EXCLUDED.description,updated_at=now() RETURNING slug",
            session.session_id,
            slug,
            session.business_profile.business_name,
            (session.business_summary or "")[:10000],
        )
        return business_setup(session, fallback_url=f"{self.public_base_url}/business/{slug}")

    async def process(self, job):
        session_id = UUID(json.loads(job.payload)["session_id"])
        async with self.pool.acquire() as sql:
            # Serializes retries across replicas, including crash-after-provider-success recovery.
            await sql.execute("SELECT pg_advisory_lock(hashtextextended($1,0))", str(session_id))
            try:
                row = await sql.fetchrow(
                    "SELECT p.*,c.connection_id,c.phone_number_id FROM public_business_pages p "
                    "JOIN whatsapp_connections c USING(session_id) "
                    "WHERE p.session_id=$1 AND NOT p.disabled AND c.status='active'",
                    session_id,
                )
                if not row or row["destination"]:
                    return
                credential = await self.vault.read(row["connection_id"])
                token = credential.access_token
                path = f"{row['phone_number_id']}/message_qrdls"
                headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
                result = await self.meta._request("GET", path, headers=headers)
                link = next(
                    (
                        link
                        for item in result.get("data", [])
                        if isinstance(item, dict)
                        if (link := whatsapp_link(item.get("deep_link_url")))
                    ),
                    None,
                )
                if not link:
                    result = await self.meta._request(
                        "POST",
                        path,
                        headers=headers,
                        json={"prefilled_message": "Hello", "generate_qr_image": "PNG"},
                    )
                    link = whatsapp_link(result.get("deep_link_url"))
                if not link:
                    raise RuntimeError("whatsapp_short_link_unavailable")
                await sql.execute(
                    "UPDATE public_business_pages SET destination=$2,updated_at=now() "
                    "WHERE session_id=$1 AND NOT disabled",
                    session_id,
                    link,
                )
            finally:
                await sql.execute(
                    "SELECT pg_advisory_unlock(hashtextextended($1,0))", str(session_id)
                )


@router.get("/business/{slug}")
async def public_page(slug: str, request: Request):
    pages = getattr(request.app.state.container, "public_business", None)
    if not pages or not re.fullmatch(r"[a-z0-9-]{1,100}", slug):
        raise HTTPException(404, "Organization not found")
    row = await pages.pool.fetchrow(
        "SELECT p.*,c.status AS connection_status FROM public_business_pages p "
        "LEFT JOIN whatsapp_connections c USING(session_id) WHERE slug=$1 AND NOT p.disabled",
        slug,
    )
    if not row:
        raise HTTPException(404, "Organization not found")
    headers = {
        "Cache-Control": "no-store",
        "X-Robots-Tag": "noindex",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "Referrer-Policy": "no-referrer",
    }
    destination = whatsapp_link(row["destination"])
    if destination and row["connection_status"] == "active":
        return RedirectResponse(destination, status_code=302, headers=headers)
    name, description = escape(row["name"]), escape(row["description"])
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{name}</title><style>body{{font:18px system-ui;background:#f5f7fc;"
        "color:#172033;max-width:720px;margin:64px auto;padding:24px}}"
        "p{white-space:pre-wrap;line-height:1.6}</style>"
        f"<main><h1>{name}</h1><p>{description}</p>"
        "<p>WhatsApp contact is being set up.</p></main></html>",
        headers=headers,
    )
