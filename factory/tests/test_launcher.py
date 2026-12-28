import json
from uuid import uuid4

import httpx
import launcher
import pytest


def test_only_latest_status_transition_grants_opt_in(monkeypatch):
    def event(actor):
        return {
            "author": {"accountId": actor},
            "items": [{"fieldId": "status", "toString": launcher.READY}],
        }

    events = [event("owner"), event("stranger")]
    monkeypatch.setattr(launcher, "entries", lambda *a: events)
    assert not launcher.opted_in(None, "SCRUM-1", "owner")
    events.append(event("owner"))
    assert launcher.opted_in(None, "SCRUM-1", "owner")


def comment(message, author="owner", number=10):
    return {
        "author": {"accountId": author},
        "id": str(number),
        "body": {"type": "doc", "content": [{"type": "text", "text": message}]},
    }


def test_reply_must_be_authorized_current_and_explicit():
    state = dict(run=str(uuid4()), comment="3", action="approve")
    yes = "Approve " + state["run"]
    invalid = [
        comment(yes, "other"),
        comment(yes, number=1),
        comment(yes + " later"),
        comment("Approve " + str(uuid4())),
    ]
    assert launcher.reply(invalid, "owner", state) is None
    assert launcher.reply([comment(yes)], "owner", state) == ("approved", "10")
    state["action"] = "clarify"
    assert launcher.reply([comment(yes)], "owner", state) is None
    assert launcher.reply([comment("Reply " + state["run"] + " tenant only")], "owner", state) == (
        "answer",
        "tenant only",
    )


@pytest.mark.parametrize("interrupt", [False, True])
def test_durable_jira_roundtrip(tmp_path, monkeypatch, interrupt):
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    for k, v in dict(FACTORY_APPROVER="owner", JIRA_FACTORY_ACCOUNT_ID="factory").items():
        monkeypatch.setenv(k, v)
    fields = {"summary": "Test", "status": {"name": launcher.READY}}
    replies = []
    transitions = []
    calls = []

    def handler(req):
        path = req.url.path
        if path.endswith("search/jql"):
            issues = (
                [{"key": "SCRUM-1", "fields": fields}]
                if fields["status"]["name"] == launcher.READY
                else []
            )
            data = {"issues": issues}
        elif path.endswith("myself"):
            data = {"accountId": "factory"}
        elif path.endswith("comment"):
            if req.method == "POST":
                replies.append(
                    dict(
                        comment("", "factory", len(replies) + 1),
                        body=json.loads(req.content)["body"],
                    )
                )
                data = {"id": replies[-1]["id"]}
            else:
                data = {"comments": replies, "total": len(replies)}
        elif path.endswith("transitions"):
            if req.method == "POST":
                target = json.loads(req.content)["transition"]["id"]
                transitions.append(target)
                fields["status"]["name"] = target
                data = {}
            else:
                data = {
                    "transitions": [
                        {"id": s, "to": {"name": s}}
                        for s in [*launcher.STATES.values(), launcher.WAIT, launcher.BLOCK, "To Do"]
                    ]
                }
        else:
            data = {"fields": fields}
        return httpx.Response(200, json=data)

    monkeypatch.setattr(launcher, "opted_in", lambda *a: True)

    def run(state):
        calls.append(state["stage"])
        if interrupt:
            raise KeyboardInterrupt
        if state["stage"] == "architecture_review":
            return {"outcome": "approve", "report": {"recommendation": "Good"}}
        return {"outcome": "success", "report": {"summary": "Plan"}}

    monkeypatch.setattr(launcher, "execute", run)
    with httpx.Client(
        base_url="https://example.org", transport=httpx.MockTransport(handler)
    ) as client:

        def poll():
            launcher.poll(client, "revision", True)

        if interrupt:
            with pytest.raises(KeyboardInterrupt):
                poll()
        for _ in range(8):
            poll()
        if interrupt:
            assert calls == ["triage"]
            assert transitions[-1] == launcher.BLOCK
            assert len(replies) == 1
            return
        assert calls == ["triage", "planning", "architecture_review"]
        assert transitions[-1] == launcher.WAIT
        path = tmp_path / "SCRUM-1.json"
        state = json.loads(path.read_text())
        replies.append(comment("Approve " + state["run"]))
        poll()
        poll()
        assert json.loads(path.read_text())["phase"] == "closed"
        assert transitions[-1] == "To Do"
        assert len(replies) == 5
