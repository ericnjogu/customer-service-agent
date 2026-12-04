from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.adapters.whatsapp import TenantAwareWhatsAppSender, WhatsAppCredentials
from app.models import TenantConfig


@pytest.mark.parametrize("prefix", ["", "   ", "a\nb", "a\rb", "a\u2028b", "x" * 81])
def test_invalid_prefix(prefix):
    with pytest.raises(ValidationError):
        TenantConfig(tenant_id="one", bot_response_prefix=prefix)


def test_prefix_default_and_whitespace():
    assert TenantConfig(tenant_id="one").bot_response_prefix == "🤖 Ristoh AI:"
    assert (
        TenantConfig(tenant_id="one", bot_response_prefix="  Support:  ").bot_response_prefix
        == "Support:"
    )


async def test_whatsapp_prefix_is_tenant_specific_and_only_formats_outbound_text():
    configs = {
        "one": TenantConfig(tenant_id="one"),
        "two": TenantConfig(tenant_id="two", bot_response_prefix="Bakery assistant:"),
    }
    repository = SimpleNamespace(get=AsyncMock(side_effect=lambda tenant: configs[tenant]))
    credentials = SimpleNamespace(
        resolve=AsyncMock(
            return_value=WhatsAppCredentials(access_token="test-token", phone_number_id="phone")
        )
    )
    sender = TenantAwareWhatsAppSender(credentials, repository)
    answer = "We open at nine."
    with patch(
        "app.adapters.whatsapp.WhatsAppCloudClient.send_message", new_callable=AsyncMock
    ) as send:
        await sender.send_message("254700000001", answer, tenant_id="one")
        send.assert_awaited_with("254700000001", "🤖 Ristoh AI:\nWe open at nine.")
        await sender.send_message("254700000001", answer, tenant_id="two")
        send.assert_awaited_with("254700000001", "Bakery assistant:\nWe open at nine.")
    assert answer == "We open at nine."


async def test_prefix_database_default_custom_value_and_restart():
    import os
    from uuid import uuid4

    import asyncpg

    from app.adapters.postgres import PostgresDatabase, PostgresTenantConfigRepository

    url = os.getenv("AGENT_WHATSAPP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set AGENT_WHATSAPP_TEST_DATABASE_URL to disposable PostgreSQL")
    admin = await asyncpg.connect(url)
    namespace = "prefix_" + uuid4().hex
    await admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    await admin.execute(f'CREATE SCHEMA "{namespace}"')
    db = PostgresDatabase(
        url, connect_kwargs={"server_settings": {"search_path": f"{namespace},public"}}
    )
    try:
        await db.initialize()
        await db.pool.execute(
            "INSERT INTO tenants(tenant_id,slug,display_name) VALUES('one','one','One')"
        )
        repo = PostgresTenantConfigRepository(db)
        assert (await repo.upsert("one")).bot_response_prefix == "🤖 Ristoh AI:"
        await db.pool.execute(
            "UPDATE tenants SET bot_response_prefix='Bakery assistant:' WHERE tenant_id='one'"
        )
        assert (await repo.get("one")).bot_response_prefix == "Bakery assistant:"
        for invalid in ("", " ", "a\nb", "a\rb", "a\u2028b", "x" * 81):
            with pytest.raises(asyncpg.CheckViolationError):
                await db.pool.execute(
                    "UPDATE tenants SET bot_response_prefix=$1 WHERE tenant_id='one'", invalid
                )
        await db.close()
        await db.initialize()
        assert (await repo.get("one")).bot_response_prefix == "Bakery assistant:"
    finally:
        await db.close()
        await admin.execute(f'DROP SCHEMA "{namespace}" CASCADE')
        await admin.close()
