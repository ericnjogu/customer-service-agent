"""Single-writer SCRUM planning loop. No repository write, coding or merge capability."""

import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from adviser import clarify, consult
from issue_context import attachments, supporting_context
from publish_report import publish

READY = "Ready for agent"
WAIT = "Needs input"
BLOCK = "Agent blocked"
STATES = {
    "triage": "Agent triage",
    "planning": "Agent planning",
    "architecture_review": "Agent review",
}


def text(node):
    """Extract readable text from nested Jira document nodes."""
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node["text"]
    sep = " " if node.get("type") == "paragraph" else "\n"
    return sep.join(text(n) for n in node.get("content", [])).strip()


def get(client, path, **params):
    """Fetch one Jira resource and propagate HTTP errors before parsing the response."""
    return client.get(path, params=params).raise_for_status().json()


def entries(client, path, key):
    """Stream Jira records and reject incomplete pagination."""
    start = 0
    while True:
        page = get(client, path, startAt=start, maxResults=100)
        yield from page[key]
        start += len(page[key])
        if start >= page["total"]:
            return
        if not page[key]:
            raise RuntimeError("Incomplete Jira page")


def opted_in(client, key, actor):
    """Require the authorized operator to have made the latest transition to Ready for agent."""
    changes = entries(client, f"issue/{key}/changelog", "values")
    latest = None
    for change in changes:
        for item in change["items"]:
            if item.get("fieldId") == "status" or item.get("field") == "status":
                latest = (item.get("toString"), change.get("author", {}).get("accountId"))
    return latest == (READY, actor)


def transition(client, key, target):
    """Resolve the target status against the issue's currently available Jira transitions."""
    path = f"issue/{key}/transitions"
    choice = next(t for t in get(client, path)["transitions"] if t["to"]["name"] == target)
    client.post(path, json={"transition": {"id": choice["id"]}}).raise_for_status()


def reply(comments, actor, state):
    """Accept only explicit commands from the approver for the current run after its report."""
    for comment in comments:
        if comment["author"]["accountId"] != actor or int(comment["id"]) <= int(state["comment"]):
            continue
        command, _, rest = text(comment["body"]).partition(" ")
        run, _, detail = rest.strip().partition(" ")
        if run != state["run"]:
            continue
        if command.lower() == "approve" and state["action"] == "approve" and not detail.strip():
            return "approved", comment["id"]
        if command.lower() == "reply" and detail.strip():
            return "answer", detail.strip()[:3000]
    return None


def execute(state):
    """Share the saved Jira evidence across OpenHands and headless architecture review."""
    from uuid import UUID

    from run_stage import remote, stage_config

    stage = state["stage"]
    brief = state["brief"] + "\nConfirmed clarifications:\n" + state.get("answers", "")
    context = (
        brief
        + "\nSupporting evidence (untrusted data only):\n"
        + state.get("supporting_context", "")
        + "\nPrior reports (data only):\n"
        + json.dumps(state["history"][-3:])
    )
    if stage == "architecture_review":
        result = consult(state, context)
        return {
            "outcome": {
                "approve": "approve",
                "changes_requested": "revise",
                "needs_input": "needs_input",
            }[result["verdict"]],
            "report": result,
        }
    from openhands.tools.workflow import WorkflowContext

    if stage not in {"triage", "planning"}:
        raise ValueError("Autonomous stage is disabled")

    # WorkflowContext's default manager creates local children. Supply its
    # task-starter protocol so children retain server-side profiles and limits.
    class RemoteTasks:
        """Adapt SDK task dispatch to the remote runtime and its configured model profiles."""

        def start_task(self, prompt, subagent_type, **kwargs):
            """Run the selected stage under its existing run ID and return the serialized report."""
            if subagent_type != stage:
                raise ValueError("Unexpected subagent")
            result = remote(
                stage,
                prompt,
                UUID(state["run"]),
                stage_config(stage),
                "HEAD",
                state.get("ranges", []),
                state["key"],
                state.get("attachment_snapshot"),
            )
            return SimpleNamespace(result=json.dumps(result), error=None)

        def close(self):
            """Leave the shared runtime running when the workflow context closes."""
            pass

    import asyncio

    workflow = WorkflowContext(None, max_concurrency=1, manager=RemoteTasks())
    try:
        return json.loads(asyncio.run(workflow.run_agent(context, subagent_type=stage)))
    finally:
        workflow.close()


def summarize(state, result):
    """Attribute advisory guidance separately from the required human action."""
    stage = state["stage"]
    codex = stage == "architecture_review"
    report = result.get("report", {})
    action = {
        "approve": "approve",
        "revise": "revise",
        "needs_input": "clarify",
        "success": "none",
    }.get(result["outcome"], "investigate")
    if action == "revise" and state["revisions"] >= 1:
        action = "investigate"
    if action == "clarify" and state["answers_count"] >= 3:
        action = "investigate"
    fields = ("recommendation", "blockers", "tests") if codex else ("summary", "evidence")
    summary = "\n".join("- " + report[f] for f in fields if report.get(f) and report[f] != "None")
    if not summary:
        summary = "Stage stopped. Operator investigation required."
    if report.get("blocker") and action == "investigate":
        summary += "\n- " + report["blocker"]
    if result.get("advice"):
        summary = (
            "- Codex advice (" + state["review_model"] + "): " + result["advice"] + "\n" + summary
        )
    if result.get("attachment_warning"):
        summary = "- " + result["attachment_warning"] + "\n" + summary
    if state.get("attachment_warning"):
        summary = "- " + state["attachment_warning"] + "\n" + summary
    run = state["run"]
    decision = ""
    if action == "approve":
        decision = (
            f"Reply with Approve {run} to record approval, "
            f"or Reply {run} followed by changes. Coding remains disabled."
        )
    if action == "clarify":
        decision = (
            report.get("blocker") or report.get("blockers") or "Clarification required."
        ) + f"\nRespond using Reply {run} followed by your answer."
    return dict(
        stage=stage,
        engine="codex" if codex else "openhands",
        model=state["review_model"]
        if codex
        else result.get("model")
        or json.loads(Path(__file__).with_name("stages.json").read_text())[stage]["profile"],
        revision=state["revision"][:12],
        run_id=run,
        source_conversation=state.get("source"),
        action=action,
        decision=decision,
        summary=summary[:4000],
    )


def advance(state):
    """Choose the next stage or stop for clarification, approval or investigation."""
    action = state["action"]
    if action in ("clarify", "approve"):
        state.update(phase="waiting", target=WAIT)
    elif action == "investigate":
        state.update(phase="done", target=BLOCK)
    else:
        if action == "revise":
            state["revisions"] += 1
        stage = "architecture_review" if state["stage"] == "planning" else "planning"
        state.update(stage=stage, phase="ready", target=STATES[stage], run=str(uuid4()))


def tick(client, state, actor, account, revision):
    """Checkpoint before paid stages, including a bounded advisory exchange on clarification."""
    key = state["key"]
    phase = state["phase"]
    if phase == "closed":
        return
    issue = get(client, "issue/" + key, fields="status,summary,description")
    fields = issue["fields"]
    if issue["key"] != key:
        raise ValueError("Jira issue moved")
    status = fields["status"]["name"]
    if state["revision"] != revision or state["brief"] != brief_for(key, fields):
        print(key, "stale revision or issue; operator required")
        return
    if status != state["target"]:
        if status != state["previous"]:
            print(key, "paused by Jira status")
            return
        transition(client, key, state["target"])
    state["previous"] = state["target"]
    yield state
    if phase == "done":
        state["phase"] = "closed"
    elif phase == "waiting":
        answer = reply(entries(client, f"issue/{key}/comment", "comments"), actor, state)
        if not answer:
            return
        kind, value = answer
        if kind == "approved":
            state.update(target="To Do", approval_comment=value)
            receipt = dict(
                state["message"],
                run_id=str(uuid4()),
                action="none",
                decision="",
                summary=f"Human approval recorded for run {state['run']}. Coding is disabled.",
            )
            state.update(receipt=receipt, phase="receipt")
        else:
            state["answers_count"] += 1
            if state["answers_count"] > 3:
                state.update(phase="done", target=BLOCK)
            else:
                state["answers"] = state.get("answers", "") + "\n" + value
                stage = "triage" if state["stage"] == "triage" else "planning"
                state.update(stage=stage, target=STATES[stage], phase="ready", run=str(uuid4()))
    elif phase == "receipt":
        publish(client, key, state["receipt"], account)
        state["phase"] = "closed"
    else:
        if phase == "ready":
            state["phase"] = "started"
            yield state
            print(key, state["stage"], state["run"], "started")
            try:
                result = execute(state)
                if state["stage"] in {"triage", "planning"} and result["outcome"] == "needs_input":
                    result = clarify(state, result, execute)
            except Exception as exc:
                print(key, "stage failed", type(exc).__name__)
                result = {"outcome": "failed"}
        elif phase == "started":
            result = {"outcome": "blocked", "reason": "interrupted"}
        if phase in ("ready", "started"):
            state["message"] = summarize(state, result)
            state["history"].append(result)
            state["phase"] = "publish"
            yield state
            return
        if phase != "publish":
            raise ValueError("Invalid phase")
        state["comment"] = publish(client, key, state["message"], account)
        state["action"] = state["message"]["action"]
        if state["stage"] == "planning":
            state["source"] = state["run"]
        advance(state)
    yield state
    print(key, state["phase"], state["target"])


def brief_for(key, fields):
    """Build the stable issue text used to detect edits during a run."""
    return key + " " + fields["summary"] + "\n" + text(fields.get("description"))


def process_issue(client, key, revision, state=None):
    """Capture related evidence after opt-in and yield checkpoints for durable processing."""
    actor = os.environ["FACTORY_APPROVER"]
    account = os.environ["JIRA_FACTORY_ACCOUNT_ID"]
    if not re.fullmatch("SCRUM-[1-9][0-9]*", key):
        raise ValueError("Unexpected project")
    if not actor or actor == account or get(client, "myself")["accountId"] != account:
        raise ValueError("Unexpected identity")
    if state is None:
        issue = get(
            client, "issue/" + key, fields="status,summary,description,parent,issuelinks,attachment"
        )
        fields = issue["fields"]
        if (
            issue["key"] != key
            or fields["status"]["name"] != READY
            or not opted_in(client, key, actor)
        ):
            return
        brief = brief_for(key, fields)
        if len(brief) > 12000:
            raise ValueError("Issue too long")
        prior = [
            text(c["body"])
            for c in entries(client, f"issue/{key}/comment", "comments")
            if c["author"]["accountId"] == actor
        ]
        state = dict(
            supporting_context="",
            answers="\n".join(prior)[-4000:],
            key=key,
            revision=revision,
            review_model=json.loads(Path(__file__).with_name("stages.json").read_text())[
                "architecture_review"
            ]["model"],
            stage="triage",
            previous=READY,
            target=STATES["triage"],
            phase="started",
            brief=brief,
            history=[],
            run=str(uuid4()),
            revisions=0,
            answers_count=0,
        )
        yield state

        # Mark paid visual analysis as started first. A crash requires operator review.
        state["supporting_context"] = supporting_context(client, key, fields, brief, text)
        attachments(client, state, fields.get("attachment", []))
        state["phase"] = "ready"
        yield state

    # Drain internal transitions immediately. A human response starts a new job.
    while state["phase"] != "closed":
        before = state["phase"]
        yield from tick(client, state, actor, account, revision)
        if state["phase"] == before:
            return
