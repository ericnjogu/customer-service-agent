from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.business_prefill import business_setup, public_website
from app.public_business import PublicBusinessPages, router, whatsapp_link


def session(website=None, contacts=()):
    return SimpleNamespace(
        session_id="test",
        username_email_verified=True,
        admin=SimpleNamespace(username_email="owner@example.com"),
        website_url=None,
        business_summary="<script>private()</script>",
        business_profile=SimpleNamespace(
            business_name="Bakery", business_email="sales@example.com", website_url=website
        ),
        contact_info=contacts,
    )


@pytest.mark.parametrize(
    "value,expected",
    [
        (" example.co.ke ", "https://example.co.ke/"),
        ("https://example.co.ke", "https://example.co.ke/"),
        ("https://www/example.co.ke", None),
        ("javascript:alert(1)", None),
        ("ftp://example.com", None),
        ("http://127.0.0.1", None),
        ("https://user:pass@example.com", None),
        ("", None),
        (None, None),
    ],
)
def test_url_validation(value, expected):
    assert public_website(value) == expected


def test_website_social_fallback_and_verified_admin_email():
    s = session(
        "example.com", [SimpleNamespace(kind="instagram", url="https://instagram.com/bakery")]
    )
    assert business_setup(s)["business"]["website"] == "https://example.com/"
    s.business_profile.website_url = None
    assert business_setup(s)["business"]["website"] == "https://instagram.com/bakery"
    s.contact_info = []
    assert "website" not in business_setup(s)["business"]
    assert business_setup(s, fallback_url="https://ristoh.co.ke/business/bakery")["business"][
        "website"
    ].endswith("/bakery")
    assert business_setup(s)["business"]["email"] == "owner@example.com"
    s.business_profile.business_email = ""
    assert business_setup(s)["business"]["email"] == "owner@example.com"
    s.username_email_verified = False
    assert "email" not in business_setup(s)["business"]
    assert "address" not in business_setup(s)["business"]
    s.business_profile = None
    assert business_setup(s) == {}


@pytest.mark.parametrize(
    "link,valid",
    [
        ("https://api.whatsapp.com/message/ABC123", True),
        ("https://wa.me/message/ABC123", True),
        ("https://api.whatsapp.com.attacker.test/message/ABC", False),
        ("https://user@wa.me/123", False),
        ("javascript:alert(1)", False),
    ],
)
def test_destination_allowlist(link, valid):
    assert bool(whatsapp_link(link)) == valid


async def test_page_escapes_html_and_redirects_only_active_connection():
    pool = AsyncMock()
    pool.fetchrow.return_value = {
        "name": "<script>x</script>",
        "description": "<img src=x>",
        "destination": None,
        "connection_status": None,
    }
    app = FastAPI()
    app.include_router(router)
    app.state.container = SimpleNamespace(
        public_business=PublicBusinessPages(pool, None, None, "https://css.ristoh.co.ke")
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as client:
        response = await client.get("/business/bakery")
        assert response.status_code == 200
        assert "&lt;script&gt;" in response.text
        assert "<img" not in response.text
        pool.fetchrow.return_value.update(
            destination="https://wa.me/message/ABC", connection_status="connected"
        )
        assert (await client.get("/business/bakery")).status_code == 200
        pool.fetchrow.return_value["connection_status"] = "active"
        response = await client.get("/business/bakery?url=https://attacker.test")
        assert response.status_code == 302
        assert response.headers["location"] == "https://wa.me/message/ABC"
        assert response.headers["cache-control"] == "no-store"
        pool.fetchrow.return_value = None
        assert (await client.get("/business/missing")).status_code == 404


async def test_redirect_uses_only_authorized_session_prefill(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from uuid import uuid4

    from app.api import whatsapp_signup

    session_id = uuid4()
    saved = session("https://example.com")
    signup = SimpleNamespace(
        require_browser=AsyncMock(), start=AsyncMock(return_value={"state": "s" * 32})
    )
    sessions = SimpleNamespace(get_session=AsyncMock(return_value=saved))
    app = FastAPI()
    app.include_router(whatsapp_signup.router)
    app.state.container = SimpleNamespace(whatsapp_signup=signup, onboarding_sessions=sessions)
    monkeypatch.setattr(
        whatsapp_signup,
        "get_settings",
        lambda: SimpleNamespace(
            onboarding_whatsapp_enabled=True,
            web_public_base_url="https://test",
            onboarding_whatsapp_mode="coexistence",
            meta_app_id="123",
            meta_signup_configuration_id="config",
            meta_graph_api_version="v25.0",
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as client:
        response = await client.post(
            f"/onboarding/sessions/{session_id}/whatsapp/redirect/start",
            headers={"Origin": "https://test"},
        )
    import json

    extras = json.loads(parse_qs(urlsplit(response.json()["authorization_url"]).query)["extras"][0])
    assert extras["setup"]["business"]["website"] == "https://example.com/"
    assert extras["setup"]["business"]["email"] == "owner@example.com"
    assert extras["featureType"] == "whatsapp_business_app_onboarding"
    assert extras["version"] == "v4"
    sessions.get_session.assert_awaited_once_with(session_id)
    signup.require_browser.assert_awaited_once()


@pytest.mark.parametrize(
    "origin",
    ["https://css.ristoh.co.ke/", "https://example.ngrok-free.dev", "http://localhost:8080"],
)
async def test_page_url_uses_application_origin(origin):
    pool = AsyncMock()
    pool.fetchval.return_value = "bakery-123"
    pages = PublicBusinessPages(pool, None, None, origin)
    setup = await pages.setup(session())
    # Localhost is deliberately not a public website prefill; public origins are valid.
    if "localhost" in origin:
        assert "website" not in setup["business"]
    else:
        assert setup["business"]["website"] == origin.rstrip("/") + "/business/bakery-123"
