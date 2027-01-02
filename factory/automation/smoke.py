"""Exercise the locked upstream app using disposable PostgreSQL and a simulated agent."""

import hashlib
import hmac
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from queue import Queue
from unittest.mock import patch
from urllib.parse import urlsplit

from server import configure


def exercise(data: Path, restart: bool) -> None:
    """Reject anonymous management and forged events, then replay after a process restart."""
    configure(data)
    from fastapi.testclient import TestClient
    from openhands.automation.app import app
    from openhands.automation.execution import DispatchResult

    dispatched = Queue()

    async def simulate_agent(**kwargs):
        """Capture the real dispatcher handoff without starting a model or a shell."""
        dispatched.put(kwargs["env_vars"])
        return DispatchResult(success=True)

    prefix = "/api/automation/v1"
    with (
        patch("openhands.automation.dispatcher.execute_in_context", simulate_agent),
        TestClient(app) as client,
    ):
        assert client.get("/ready").is_success
        assert client.get(prefix + "/webhooks").status_code in (401, 403)
        auth = {"Authorization": "Bearer " + os.environ["AUTOMATION_LOCAL_API_KEY"]}
        assert client.get(prefix + "/capabilities", headers=auth).is_success
        if not restart:
            hook = (
                client.post(
                    prefix + "/webhooks",
                    headers=auth,
                    json={
                        "name": "Pilot",
                        "source": "pilot",
                        "event_key_expr": "webhookEvent",
                        "signature_header": "X-Hub-Signature",
                        "event_id_header": "X-Atlassian-Webhook-Identifier",
                        "webhook_secret": os.environ["TEST_SECRET"],
                    },
                )
                .raise_for_status()
                .json()
            )
            (data / "path").write_text(urlsplit(hook["webhook_url"]).path)
            response = client.post(
                prefix + "/preset/prompt",
                headers=auth,
                json={
                    "name": "Ristoh pilot",
                    "prompt": "Return the word ready.",
                    "enabled": True,
                    "trigger": {"type": "event", "source": "pilot", "on": "factory.test"},
                },
            )
            assert response.is_success, response.text
        path = (data / "path").read_text()
        payload = b'{"webhookEvent":"factory.test"}'
        headers = {"X-Atlassian-Webhook-Identifier": "pilot-1", "Content-Type": "application/json"}
        assert client.post(path, headers=headers, content=payload).status_code in (400, 401, 403)
        headers["X-Hub-Signature"] = "sha256=" + "0" * 64
        assert client.post(path, headers=headers, content=payload).status_code in (401, 403)
        headers["X-Hub-Signature"] = (
            "sha256="
            + hmac.new(os.environ["TEST_SECRET"].encode(), payload, hashlib.sha256).hexdigest()
        )
        result = client.post(path, headers=headers, content=payload).raise_for_status().json()
        assert result["received"] and len(result["runs_created"]) == (0 if restart else 1), result

        if not restart:
            handoff = dispatched.get(timeout=30)
            callback = urlsplit(handoff["AUTOMATION_CALLBACK_URL"]).path
            assert callback == f"{prefix}/runs/{result['runs_created'][0]}/complete"
            response = client.post(
                callback,
                headers={"Authorization": "Bearer " + handoff["AUTOMATION_CALLBACK_API_KEY"]},
                json={"status": "COMPLETED"},
            ).raise_for_status()
            assert response.json()["status"] == "COMPLETED"
        assert dispatched.empty()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        exercise(Path(sys.argv[1]), sys.argv[2] == "restart")
    else:
        with tempfile.TemporaryDirectory() as directory:
            env = dict(
                PATH=os.environ["PATH"],
                HOME=directory,
                AUTOMATION_DB_HOST="127.0.0.1",
                AUTOMATION_DB_POOL_SIZE="4",
                AUTOMATION_DB_MAX_OVERFLOW="2",
                AUTOMATION_DB_PORT=os.environ.get("PILOT_TEST_PORT", "5432"),
                AUTOMATION_DB_USER="openhands_automation_runner",
                AUTOMATION_DB_NAME="openhands_automation",
                AUTOMATION_DB_PASS=os.environ["PILOT_TEST_PASSWORD"],
                AUTOMATION_DB_SSL_MODE=os.environ.get("PILOT_TEST_SSL", "disable"),
                AUTOMATION_KV_SECRET=secrets.token_hex(32),
                AUTOMATION_DISPATCHER_INTERVAL_SECONDS="1",
                AUTOMATION_LOCAL_API_KEY=secrets.token_hex(32),
                AUTOMATION_AGENT_SERVER_API_KEY=secrets.token_hex(32),
                AUTOMATION_AGENT_SERVER_URL="http://127.0.0.1:1",
                LITELLM_LOCAL_MODEL_COST_MAP="True",
                TEST_SECRET=secrets.token_hex(32),
            )
            for phase in ("first", "restart"):
                subprocess.run([sys.executable, __file__, directory, phase], env=env, check=True)
