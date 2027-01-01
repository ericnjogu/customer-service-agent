import asyncio
import hmac
import json
import os
from functools import partial
from uuid import uuid4

import asyncpg
import httpx
import issue_context
import jira_events as events
import launcher
import pytest
import run_stage
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

SECRET = b"test-signature"


def body(key="SCRUM-1", actor="owner"):
    """Build a Jira update with a selectable project key and actor."""
    return json.dumps(
        dict(issue={"key": key}, webhookEvent="jira:issue_updated", user={"accountId": actor})
    ).encode()


def headers(data, identifier="evt"):
    """Sign the exact test payload and attach a stable delivery identifier."""
    return {
        "X-Hub-Signature": "sha256=" + hmac.digest(SECRET, data, "sha256").hex(),
        "X-Atlassian-Webhook-Identifier": identifier,
    }


def client(pool):
    """Expose only the webhook route for request validation tests."""
    app = web.Application()
    app.router.add_post("/webhooks/jira", events.receiver(pool, SECRET, "factory"))
    return TestClient(TestServer(app))


def test_webhook_rejects_tampering_and_ignores_irrelevant_events():
    """Distinguish signature failures, ignored deliveries and unavailable storage."""

    async def check():
        """Send signed and modified payloads through the HTTP handler."""
        async with client(None) as c:
            for data, expected in [
                (body() + b" ", 401),
                (body("OTHER-2"), 204),
                (body(actor="factory"), 204),
                (body(), 503),
            ]:
                sig = headers(body() if expected == 401 else data)
                assert (await c.post("/webhooks/jira", data=data, headers=sig)).status == expected

    asyncio.run(check())


@pytest.mark.skipif(
    not os.getenv("FACTORY_TEST_DSN"), reason="Set FACTORY_TEST_DSN to disposable PostgreSQL"
)
def test_delivery_restart_and_approval(monkeypatch, tmp_path):
    """Verify retry, persisted Jira context, restart and approval against PostgreSQL."""
    monkeypatch.setenv("FACTORY_APPROVER", "owner")
    monkeypatch.setenv("JIRA_FACTORY_ACCOUNT_ID", "factory")
    comments = []
    stages = []
    fields = {"summary": "Test", "status": {"name": launcher.READY}, "parent": {"key": "SCRUM-2"}}

    monkeypatch.setattr(issue_context, "STORE", tmp_path)
    fields["attachment"] = [dict(id="13", mimeType="text/plain", size=5)]
    downloads = []
    unavailable = True

    def jira(req):
        """Simulate a temporary Jira outage followed by the issue and comment lifecycle."""
        nonlocal unavailable
        if unavailable:
            unavailable = False
            return httpx.Response(503)
        path = req.url.path
        if path.endswith("attachment/content/13"):
            downloads.append(path)
            return httpx.Response(200, content=b"notes")
        if path.endswith("myself"):
            data = dict(accountId="factory")
        elif path.endswith("issue/SCRUM-2"):
            data = dict(key="SCRUM-2", fields={"summary": "Related requirements", "security": None})
        elif path.endswith("changelog"):
            data = dict(
                total=1,
                values=[
                    dict(
                        author=dict(accountId="owner"),
                        items=[dict(fieldId="status", toString=launcher.READY)],
                    )
                ],
            )
        elif path.endswith("transitions"):
            if req.method == "POST":
                fields["status"]["name"] = json.loads(req.content)["transition"]["id"]
            data = dict(
                transitions=[
                    dict(id=s, to=dict(name=s))
                    for s in (*launcher.STATES.values(), launcher.WAIT, "To Do")
                ]
            )
        elif path.endswith("comment"):
            if req.method == "POST":
                comments.append(
                    dict(
                        id=str(len(comments) + 1),
                        author=dict(accountId="factory"),
                        body=json.loads(req.content)["body"],
                    )
                )
                data = {"id": comments[-1]["id"]}
            else:
                data = dict(total=len(comments), comments=comments)
        else:
            assert path.endswith("issue/SCRUM-1")
            data = dict(key="SCRUM-1", fields=fields)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(
        events,
        "reporter_client",
        lambda: httpx.Client(base_url="https://jira.invalid/", transport=httpx.MockTransport(jira)),
    )

    def remote(stage, *args):
        """Record delegated stages without spending inference credits."""
        assert args[-2] == "SCRUM-1"
        assert (issue_context.folder(tmp_path, "SCRUM-1", args[-1]) / "13").read_text() == "notes"
        stages.append(stage)
        return dict(outcome="success", report={"summary": "ok"})

    monkeypatch.setattr(run_stage, "remote", remote)
    original = launcher.execute

    def execute(state):
        """Stub Codex while exercising the SDK dispatch path for OpenHands."""
        if state["stage"] == "architecture_review":
            stages.append("codex")
            return dict(outcome="approve", report={"recommendation": "ok"})
        return original(state)

    monkeypatch.setattr(launcher, "execute", execute)

    async def check():
        """Isolate the queue in a disposable schema and drive the receiver across restarts."""
        dsn = os.environ["FACTORY_TEST_DSN"]
        schema = "factory_" + uuid4().hex
        admin = await asyncpg.connect(dsn)
        await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            async with asyncpg.create_pool(
                dsn, min_size=1, max_size=6, server_settings={"search_path": schema}
            ) as pool:
                await events.initialize(pool)
                with monkeypatch.context() as patch:

                    async def fail(*a, **kw):
                        """Interrupt enqueueing to verify that the delivery insert rolls back."""
                        raise RuntimeError

                    patch.setattr(events.Queries, "enqueue", fail)
                    with pytest.raises(RuntimeError):
                        await events.enqueue(pool, "failed", "SCRUM-1", "test")
                    assert await pool.fetchval("SELECT count(*) FROM jira_events") == 0
                monkeypatch.setenv("FACTORY_DATABASE_URL", dsn)
                monkeypatch.setenv("JIRA_WEBHOOK_SECRET", SECRET.decode())
                monkeypatch.setattr(
                    asyncpg,
                    "create_pool",
                    partial(asyncpg.create_pool, server_settings={"search_path": schema}),
                )
                (tmp_path / "revision").write_text("rev")

                def service(active):
                    """Start the real receiver with temporary checkpoint and revision paths."""
                    monkeypatch.setenv("FACTORY_ACTIVE", active)
                    app = web.Application()
                    app.cleanup_ctx.append(partial(events.serve, bundle=tmp_path, legacy=tmp_path))
                    return TestClient(TestServer(app))

                async def post(c, payload, id):
                    """Submit a signed delivery and return the acknowledgement status."""
                    return (
                        await c.post("/webhooks/jira", data=payload, headers=headers(payload, id))
                    ).status

                async with service("false") as c:
                    assert (await c.get("/health")).status == 200
                    assert await asyncio.gather(post(c, body(), "one"), post(c, body(), "one")) == [
                        200,
                        200,
                    ]
                    assert await pool.fetchval("SELECT count(*) FROM pgqueuer") == 1
                    assert not stages
                async with service("true") as c:

                    async def wait(id):
                        """Wait for durable completion while checking worker health."""
                        async with asyncio.timeout(25):
                            while not await pool.fetchval(
                                "SELECT completed_at FROM jira_events WHERE event_id=$1", id
                            ):
                                assert (await c.get("/health")).status == 200
                                await asyncio.sleep(0.1)

                    await wait("one")
                    assert (
                        await pool.fetchval("SELECT attempts FROM jira_events WHERE event_id='one'")
                        == 2
                    )
                    assert stages == ["triage", "planning", "codex"]
                    assert fields["status"]["name"] == launcher.WAIT
                    assert "Related requirements" in await pool.fetchval(
                        "SELECT supporting_context FROM workflow_runs"
                    )
                    run = await pool.fetchval("SELECT run FROM workflow_runs")
                    comments.append(
                        dict(
                            id="20",
                            author=dict(accountId="owner"),
                            body=dict(type="text", text="Approve " + run),
                        )
                    )
                    payload = json.dumps(
                        dict(
                            issue=dict(key="SCRUM-1"),
                            webhookEvent="comment_created",
                            comment=comments[-1],
                        )
                    ).encode()
                async with service("true") as c:
                    assert await post(c, payload, "two") == 200
                    await wait("two")
                    assert fields["status"]["name"] == "To Do"
                    assert await pool.fetchval("SELECT phase FROM workflow_runs") == "closed"
                    await events.replay("SCRUM-1")
                    await wait(
                        await pool.fetchval(
                            "SELECT event_id FROM jira_events WHERE event_type='manual'"
                        )
                    )
                    assert stages == ["triage", "planning", "codex"]
                saved = json.loads(
                    await pool.fetchval(
                        "SELECT row_to_json(w) FROM workflow_runs w WHERE key='SCRUM-1'"
                    )
                )
                assert len(downloads) == 1
                directory = issue_context.folder(tmp_path, "SCRUM-1", saved["attachment_snapshot"])
                assert (directory / "13").read_text() == "notes"
                saved.update(key="SCRUM-2")
                legacy = tmp_path / "SCRUM-2.json"
                legacy.write_text(json.dumps(saved))
                await events.initialize(pool, tmp_path)
                legacy.write_text(json.dumps(dict(saved, phase="started")))
                await events.initialize(pool, tmp_path)
                assert (
                    await pool.fetchval("SELECT phase FROM workflow_runs WHERE key='SCRUM-2'")
                    == "closed"
                )
        finally:
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")
            await admin.close()

    asyncio.run(check())
