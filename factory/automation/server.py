"""Start the private single-writer Automation Server."""

import os
import secrets
from pathlib import Path


def configure(data: Path) -> None:
    """Keep signing material stable across restarts without sharing the runtime key."""
    if not all(
        os.environ.get(key)
        for key in (
            "AUTOMATION_LOCAL_API_KEY",
            "AUTOMATION_AGENT_SERVER_API_KEY",
            "AUTOMATION_AGENT_SERVER_URL",
        )
    ):
        raise RuntimeError("Missing Automation or Agent Server authentication configuration")
    os.umask(0o077)
    key = data / "kv.key"
    database = data / "automations.db"
    if not key.exists() and not database.exists():
        with key.open("x") as stream:
            stream.write(secrets.token_hex(32))
    secret = key.read_text().strip()
    if len(secret) != 64:
        raise RuntimeError("Restore the Automation signing key and database together")
    os.environ["LOCAL_STORAGE_PATH"] = str(data / "storage")
    os.environ["AUTOMATION_KV_SECRET"] = secret
    os.environ["AUTOMATION_DB_URL"] = f"sqlite+aiosqlite:///{database}"


if __name__ == "__main__":
    import uvicorn

    configure(Path("/data"))
    uvicorn.run("openhands.automation.app:app", host="127.0.0.1", port=18001, access_log=False)
