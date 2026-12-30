import json
from uuid import uuid4

import httpx
import pytest
from publish_report import publish, render


def test_separate_review_identity_and_repeat_publication():
    """Verify reviewer attribution and idempotent publication by run ID."""
    source = str(uuid4())
    report = dict(
        stage="architecture_review",
        engine="codex",
        model="test",
        revision="abc",
        run_id=str(uuid4()),
        source_conversation=source,
        summary="Review",
        action="clarify",
    )
    with pytest.raises(ValueError):
        render(report)
    report["decision"] = "Who grants access?"
    comments = []

    def handler(req):
        """Simulate the reporting identity and store comments across retries."""
        if req.url.path.endswith("myself"):
            return httpx.Response(200, json={"accountId": "factory"})
        if req.method == "POST":
            comments.append(
                dict(id="1", author={"accountId": "factory"}, **json.loads(req.content))
            )
            return httpx.Response(201, json={"id": "1"})
        return httpx.Response(200, json={"comments": comments, "total": len(comments)})

    with httpx.Client(
        base_url="https://example.org/", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ValueError):
            publish(client, "SCRUM-1", report, "different")
        assert not comments
        for _ in range(2):
            assert publish(client, "SCRUM-1", report, "factory") == "1"
    assert len(comments) == 1
    assert "/conversations/" + source in json.dumps(comments)
    assert "/conversations/" + report["run_id"] not in json.dumps(comments)


@pytest.mark.parametrize("valid", [True, False])
def test_reporter_auth(monkeypatch, valid):
    """Verify the service account token exchange and Jira authorization headers."""
    from urllib.parse import parse_qs

    from publish_report import reporter_client

    cloud = str(uuid4())
    monkeypatch.setenv("JIRA_CLOUD_ID", cloud)
    monkeypatch.setenv("JIRA_OAUTH_CLIENT_ID", "client")
    monkeypatch.setenv("JIRA_OAUTH_CLIENT_SECRET", "test+secret")

    def handler(req):
        """Check OAuth and Jira requests without sending real credentials."""
        if req.method == "POST":
            assert str(req.url) == "https://auth.atlassian.com/oauth/token"
            assert "authorization" not in req.headers
            assert parse_qs(req.content.decode()) == {
                "grant_type": ["client_credentials"],
                "client_id": ["client"],
                "client_secret": ["test+secret"],
            }
            return httpx.Response(
                200, json={"token_type": "Bearer", "access_token": "temporary"} if valid else {}
            )
        assert valid
        assert str(req.url) == f"https://api.atlassian.com/ex/jira/{cloud}/rest/api/3/myself"
        assert req.headers["authorization"] == "Bearer temporary"
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    if not valid:
        with pytest.raises(ValueError, match="OAuth"):
            reporter_client(transport=transport)
        return
    with reporter_client(transport=transport) as client:
        client.get("myself").raise_for_status()


def test_failure_notice_excludes_untrusted_details():
    """Ensure a failed stage cannot publish raw provider errors to Jira."""
    from publish_report import failure_notice

    result = dict(
        engine="openhands",
        stage="planning",
        revision="8ca533c",
        conversation_id=str(uuid4()),
        outcome="failed",
        reason="iteration_limit",
        report="private",
    )
    body = json.dumps(render(failure_notice(result)))
    assert "Iteration limit" in body and result["conversation_id"] in body and "private" not in body
    with pytest.raises(ValueError):
        failure_notice(dict(result, outcome="success"))


def test_native_jira_formatting():
    """Check that Jira receives native formatting for actions and findings."""
    run = str(uuid4())
    blocks = render(
        dict(
            stage="architecture_review",
            engine="codex",
            model="Codex (supervised review)",
            revision="abc",
            run_id=run,
            action="approve",
            decision="Approve?",
            summary="Scope\n\n- One\n- Two\nNext",
        )
    )["content"]
    assert (
        blocks[0]["content"][0]["text"] == "Architecture review · Codex (supervised review) · abc"
    )
    for index in (0, 1, 3):
        assert blocks[index]["content"][0]["marks"] == [{"type": "strong"}]
    assert blocks[5]["type"] == "bulletList"
    assert len(blocks[5]["content"]) == 2
    assert blocks[-1]["content"][0]["text"] == f"Factory run {run}"
