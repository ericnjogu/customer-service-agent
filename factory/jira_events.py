"""Authenticated Jira wakeups. Only identifiers enter the queue."""

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
from datetime import timedelta
from functools import partial
from pathlib import Path
from uuid import uuid4

import asyncpg
from aiohttp import web
from launcher import process_issue
from pgqueuer import (
    AsyncpgDriver,
    AsyncpgPoolDriver,
    DatabaseRetryEntrypointExecutor,
    Queries,
    QueueManager,
)
from publish_report import reporter_client

LOG = logging.getLogger(__name__)
ENTRY = "factory.jira"
ISSUE = re.compile(r"SCRUM-[1-9][0-9]{0,18}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS jira_events (
    event_id text PRIMARY KEY, issue_key text NOT NULL, event_type text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0, last_error text
);
CREATE TABLE IF NOT EXISTS workflow_runs (
    key text PRIMARY KEY, revision text NOT NULL, run text NOT NULL,
    stage text NOT NULL, phase text NOT NULL, previous text NOT NULL, target text NOT NULL,
    brief text NOT NULL, answers text NOT NULL, answers_count integer NOT NULL,
    revisions integer NOT NULL, review_model text NOT NULL, action text, comment text,
    approval_comment text, source text, history jsonb NOT NULL, message jsonb,
    receipt jsonb, ranges jsonb, updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS supporting_context text;
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS attachment_snapshot text;
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS attachment_warning text;
"""
# Only variable-shaped reports and source references use JSON.
JSON_FIELDS = ("history", "message", "receipt", "ranges")
COLUMNS = (
    "key",
    "revision",
    "run",
    "stage",
    "phase",
    "previous",
    "target",
    "brief",
    "supporting_context",
    "attachment_snapshot",
    "attachment_warning",
    "answers",
    "answers_count",
    "revisions",
    "review_model",
    "action",
    "comment",
    "approval_comment",
    "source",
    *JSON_FIELDS,
)


async def checkpoint(c, state, *, importing=False):
    """Persist a workflow snapshot without overwriting newer state during legacy import."""
    args = [
        json.dumps(state[k]) if k in JSON_FIELDS and k in state else state.get(k) for k in COLUMNS
    ]
    update = (
        "NOTHING"
        if importing
        else "UPDATE SET updated_at=now()," + ",".join(f"{k}=excluded.{k}" for k in COLUMNS[1:])
    )
    await c.execute(
        f"INSERT INTO workflow_runs ({','.join(COLUMNS)}) VALUES "
        f"({','.join(f'${i + 1}' for i in range(len(args)))}) ON CONFLICT(key) DO {update}",
        *args,
    )


async def require_factory_db(c):
    """Reject a misdirected connection before installing tables or queuing work."""
    if await c.fetchval("SELECT current_database()") != "software_factory":
        raise ValueError("FACTORY_DATABASE_URL must target the dedicated software_factory database")


async def initialize(pool, legacy=None):
    """Serialize schema setup and import missing checkpoints from the previous launcher."""
    async with pool.acquire() as c, c.transaction():
        await require_factory_db(c)
        await c.execute("SELECT pg_advisory_xact_lock(228071)")
        await c.execute(SCHEMA)
        if not await c.fetchval("SELECT to_regclass('pgqueuer')"):
            await Queries(AsyncpgDriver(c)).install()
        if legacy:
            for path in sorted(legacy.glob("SCRUM-*.json")):
                state = json.loads(path.read_text())
                if state["key"] != path.stem or not ISSUE.fullmatch(path.stem):
                    raise ValueError("Invalid checkpoint")
                await checkpoint(c, state, importing=True)


async def enqueue(pool, event_id, key, kind):
    """Commit the delivery identifier and its queue job together, ignoring duplicates."""
    if not ISSUE.fullmatch(key):
        raise ValueError("Invalid project")
    async with pool.acquire() as c, c.transaction():
        created = await c.fetchval(
            """INSERT INTO jira_events(event_id,issue_key,event_type) VALUES($1,$2,$3)
               ON CONFLICT DO NOTHING RETURNING true""",
            event_id,
            key,
            kind,
        )
        if created:
            await Queries(AsyncpgDriver(c)).enqueue(ENTRY, event_id.encode())
        return bool(created)


def receiver(pool, secret, account):
    """Bind the signing secret and factory identity to the Jira webhook handler."""
    if not secret or not account:
        raise ValueError("Jira signing secret and factory identity required")

    async def receive(request):
        """Verify the raw request, filter unrelated events and acknowledge only durable work."""
        if request.headers.get("Content-Encoding", "identity") != "identity":
            raise web.HTTPUnsupportedMediaType()
        body = await request.read()
        signature = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(
            signature.encode(), request.headers.get("X-Hub-Signature", "").encode()
        ):
            raise web.HTTPUnauthorized()
        identifier = request.headers.get("X-Atlassian-Webhook-Identifier", "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", identifier):
            raise web.HTTPBadRequest()
        try:
            event = json.loads(body)
            kind = event["webhookEvent"]
            if kind not in ("jira:issue_updated", "comment_created", "jira:issue_created"):
                return web.Response(status=204)
            key = event["issue"]["key"]
            if not isinstance(key, str):
                raise ValueError
            actor = (event.get("user") or {}).get("accountId")
            if kind == "comment_created":
                actor = event["comment"]["author"]["accountId"]
        except (ValueError, TypeError, KeyError, AttributeError):
            raise web.HTTPBadRequest() from None
        if not ISSUE.fullmatch(key) or actor == account:
            return web.Response(status=204)
        try:
            async with asyncio.timeout(5):
                await enqueue(pool, identifier, key, kind)
        except Exception as exc:
            LOG.error("Jira persistence unavailable: %s", type(exc).__name__)
            raise web.HTTPServiceUnavailable() from None
        return web.Response(status=200)

    return receive


async def process(pool, revision, job):
    """Resume with saved evidence, tolerating older checkpoints without supporting context."""
    event_id = job.payload.decode()
    async with pool.acquire() as c:
        key = await c.fetchval(
            """UPDATE jira_events SET attempts=attempts+1
             WHERE event_id=$1 AND completed_at IS NULL RETURNING issue_key""",
            event_id,
        )
        if not key:
            return
        try:
            row = await c.fetchrow("SELECT * FROM workflow_runs WHERE key=$1", key)
            state = dict(row) if row else None
            if state:
                state["supporting_context"] = state["supporting_context"] or ""
                for field in JSON_FIELDS:
                    if state[field] is not None:
                        state[field] = json.loads(state[field])
                    else:
                        del state[field]
            if not state or state["phase"] != "closed":
                client = await asyncio.to_thread(reporter_client)
                try:
                    steps = process_issue(client, key, revision, state)
                    while (snapshot := await asyncio.to_thread(next, steps, None)) is not None:
                        # Commit before the next SDK/Jira call. Never hold a transaction over I/O.
                        await checkpoint(c, snapshot)
                finally:
                    await asyncio.to_thread(client.close)
            await c.execute(
                "UPDATE jira_events SET completed_at=now(),last_error=NULL WHERE event_id=$1",
                event_id,
            )
        except Exception as exc:
            reason = type(exc).__name__
            await c.execute(
                "UPDATE jira_events SET last_error=$2 WHERE event_id=$1", event_id, reason
            )
            LOG.error("Factory event failed issue=%s error=%s", key, reason)
            raise RuntimeError("Factory event processing failed") from None


def worker(pool, revision):
    """Serialize Jira jobs and hold exhausted retries for operator investigation."""
    manager = QueueManager(Queries(AsyncpgPoolDriver(pool)))

    @manager.entrypoint(
        ENTRY,
        concurrency_limit=1,
        on_failure="hold",
        executor_factory=partial(
            DatabaseRetryEntrypointExecutor, max_attempts=4, initial_delay=timedelta(seconds=5)
        ),
    )
    async def handle(job):
        """Dispatch one queued delivery against the pinned source revision."""
        await process(pool, revision, job)

    return manager


async def serve(app, *, bundle=Path("/bundle"), legacy=Path("/work/runs")):
    """Start webhook intake even when processing is paused and drain the worker on shutdown."""
    async with asyncpg.create_pool(
        os.environ["FACTORY_DATABASE_URL"], min_size=1, max_size=6
    ) as pool:
        await initialize(pool, legacy)
        manager = worker(pool, (bundle / "revision").read_text().strip())
        await manager.verify_structure()
        active = os.environ.get("FACTORY_ACTIVE") == "true"
        app.router.add_post(
            "/webhooks/jira",
            receiver(
                pool,
                os.environ["JIRA_WEBHOOK_SECRET"].encode(),
                os.environ["JIRA_FACTORY_ACCOUNT_ID"],
            ),
        )
        task = None
        if active:
            if not os.environ.get("FACTORY_APPROVER"):
                raise ValueError("Missing approver")
            task = asyncio.create_task(
                manager.run(
                    batch_size=1,
                    max_concurrent_tasks=2,
                    dequeue_timeout=timedelta(seconds=5),
                    shutdown_on_listener_failure=True,
                )
            )

        async def health(request):
            """Report a failed consumer so Kubernetes can restart the coordinator."""
            return web.Response(status=503 if task and task.done() else 200)

        app.router.add_get("/health", health)
        try:
            yield
        finally:
            if task:
                manager.shutdown.set()
                await task


async def replay(key):
    """Queue a fresh check of the issue without overriding its stored workflow state."""
    async with asyncpg.create_pool(
        os.environ["FACTORY_DATABASE_URL"], min_size=1, max_size=2
    ) as pool:
        await require_factory_db(pool)
        await enqueue(pool, "operator:" + str(uuid4()), key, "manual")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", metavar="SCRUM-123")
    args = parser.parse_args()
    if args.replay:
        asyncio.run(replay(args.replay))
    else:
        app = web.Application(client_max_size=2 * 1024 * 1024)
        app.cleanup_ctx.append(serve)
        web.run_app(app, host="0.0.0.0", port=8081, access_log=None)
