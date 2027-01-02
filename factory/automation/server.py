"""Start the private Automation Server with a dedicated PostgreSQL database."""

import os
from pathlib import Path

from sqlalchemy import URL


def configure(data: Path) -> None:
    """Fail closed before upstream migrations can touch a shared database."""
    for name in (
        "AUTOMATION_LOCAL_API_KEY",
        "AUTOMATION_AGENT_SERVER_API_KEY",
        "AUTOMATION_AGENT_SERVER_URL",
        "AUTOMATION_KV_SECRET",
        "AUTOMATION_DB_HOST",
        "AUTOMATION_DB_PASS",
    ):
        if not os.environ.get(name):
            raise RuntimeError(f"Missing {name}")
    if os.environ.get("AUTOMATION_DB_URL") or os.environ.get("AUTOMATION_GCP_DB_INSTANCE"):
        raise RuntimeError("Use the dedicated PostgreSQL connection fields")
    if os.environ.get("AUTOMATION_DB_NAME") != "openhands_automation" or (
        os.environ.get("AUTOMATION_DB_USER") != "openhands_automation_runner"
    ):
        raise RuntimeError("Expected the dedicated openhands_automation database and role")
    os.umask(0o077)
    # The upstream migration script interpolates DB_PASS directly in its fallback
    # DSN. Supply one correctly escaped URL to both Alembic and the async runtime.
    os.environ["AUTOMATION_DB_URL"] = URL.create(
        "postgresql+asyncpg",
        username=os.environ["AUTOMATION_DB_USER"],
        password=os.environ.pop("AUTOMATION_DB_PASS"),
        host=os.environ["AUTOMATION_DB_HOST"],
        port=int(os.environ.get("AUTOMATION_DB_PORT", "5432")),
        database=os.environ["AUTOMATION_DB_NAME"],
        query={"ssl": os.environ.get("AUTOMATION_DB_SSL_MODE", "require")},
    ).render_as_string(hide_password=False)
    os.environ["AUTOMATION_CREATE_DATABASE_IF_MISSING"] = "false"
    os.environ["AUTOMATION_RUN_MIGRATIONS_ON_STARTUP"] = "true"
    os.environ["LOCAL_STORAGE_PATH"] = str(data / "storage")


if __name__ == "__main__":
    import uvicorn

    configure(Path("/data"))
    uvicorn.run("openhands.automation.app:app", host="127.0.0.1", port=18001, access_log=False)
