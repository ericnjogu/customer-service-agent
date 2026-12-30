"""Publish a coordinator-reviewed stage summary through a scoped Jira account."""

import argparse
import json
import os
import re
from pathlib import Path
from uuid import UUID

import httpx
from stage_instructions import SKILLS

ACTIONS = {
    "investigate": "Factory operator attention needed. No approval requested.",
    "none": "No action needed",
    "clarify": "Clarification needed — reply with the requested information",
    "approve": "Approval needed — reply with approval or requested changes for this run",
    "revise": "Changes requested — agent revision needed, no human approval yet",
}


def failure_notice(result):
    """Build a reviewable notice from trusted metadata only."""
    models = json.loads(Path(__file__).with_name("stages.json").read_text())

    stage = result["stage"]
    if result.get("engine") != "openhands" or result.get("outcome") not in {"failed", "blocked"}:
        raise ValueError("Expected a failed or blocked OpenHands run")
    if not re.fullmatch("[a-f0-9]{7,40}", result["revision"]):
        raise ValueError("Expected a Git revision")
    reason = {
        "iteration_limit": "Iteration limit reached.",
        "budget_limit": "Budget limit reached.",
        "repeated_actions": "Repeated actions detected.",
        "invalid_report": "Invalid final report.",
        "incomplete_evidence": "Missing evidence or unresolved blocker.",
        "missing_report": "No final report.",
        "existing_conversation": "Existing conversation requires reconciliation.",
    }.get(result.get("reason"), "Inspect the conversation before retrying.")
    return dict(
        stage=stage,
        engine="openhands",
        model=models[stage]["profile"],
        revision=result["revision"],
        run_id=str(UUID(result["conversation_id"])),
        action="investigate",
        summary=f"Stage {result['outcome']}. {reason}",
    )


def render(report):
    """Validate the action and attribution and build a formatted Jira document."""
    stage = report["stage"]
    if stage not in SKILLS:
        raise ValueError("Unknown stage")
    action = report["action"]
    decision = report.get("decision", "").strip()
    if action in ("clarify", "approve") and not decision:
        raise ValueError("Specify the question or proposed decision")
    summary = report["summary"].strip()
    if not summary or len(summary) > 4000:
        raise ValueError("Provide a concise reviewed summary")
    run = UUID(report["run_id"])
    engine = report["engine"]
    if engine not in ("codex", "openhands"):
        raise ValueError("Unknown engine")

    def paragraph(text, mark=None):
        """Wrap a text node in a Jira paragraph with an optional formatting mark."""
        node = {"type": "text", "text": text}
        if mark:
            node["marks"] = [{"type": mark}]
        return {"type": "paragraph", "content": [node]}

    title = stage.replace("_", " ").capitalize()
    provider = "OpenHands" if engine == "openhands" else "Codex"
    model = report["model"]
    attribution = model if model.startswith(provider) else f"{provider} / {model}"
    blocks = [
        paragraph(f"{title} · {attribution} · {report['revision']}", "strong"),
        paragraph(f"Action — {ACTIONS[action]}", "strong"),
    ]
    if decision:
        blocks.append(paragraph(decision))
    blocks.append(paragraph("Summary", "strong"))
    for line in summary.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(("- ", "* ", "• ")):
            if blocks[-1]["type"] != "bulletList":
                blocks.append({"type": "bulletList", "content": []})
            blocks[-1]["content"].append(
                {"type": "listItem", "content": [paragraph(line[2:].strip())]}
            )
        else:
            blocks.append(paragraph(line))
    source = run if engine == "openhands" else report.get("source_conversation")
    if source:
        label = "OpenHands conversation" if engine == "openhands" else "OpenHands input reviewed"
        url = f"http://127.0.0.1:53000/conversations/{UUID(str(source))}"
        link = paragraph(label)
        link["content"][0]["marks"] = [{"type": "link", "attrs": {"href": url}}]
        blocks.append(link)
    blocks.append(paragraph(f"Factory run {run}", "em"))
    return {"type": "doc", "version": 1, "content": blocks}


def publish(client, issue, report, account):
    """Verify the reporting identity and reuse a matching run comment before posting."""
    if not re.fullmatch(r"SCRUM-[1-9][0-9]*", issue):
        raise ValueError("Expected a SCRUM issue key")
    body = render(report)
    if not account or client.get("myself").raise_for_status().json()["accountId"] != account:
        raise ValueError("Unexpected Jira publishing identity")
    path = f"issue/{issue}/comment"
    start = 0
    while True:
        page = client.get(path, params={"startAt": start}).raise_for_status().json()
        for comment in page["comments"]:
            if comment["author"]["accountId"] == account and any(
                node.get("text") == f"Factory run {UUID(report['run_id'])}"
                for paragraph in comment["body"]["content"]
                for node in paragraph.get("content", [])
            ):
                return comment["id"]
        start += len(page["comments"])
        if start >= page["total"]:
            break
        if not page["comments"]:
            raise RuntimeError("Incomplete Jira comment list")
    return client.post(path, json={"body": body}).raise_for_status().json()["id"]


def reporter_client(*, transport=None):
    """Exchange service account credentials for a Jira client scoped to the configured site."""
    cloud = UUID(os.environ["JIRA_CLOUD_ID"])
    with httpx.Client(timeout=30, transport=transport) as auth:
        response = (
            auth.post(
                "https://auth.atlassian.com/oauth/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": os.environ["JIRA_OAUTH_CLIENT_ID"],
                    "client_secret": os.environ["JIRA_OAUTH_CLIENT_SECRET"],
                },
            )
            .raise_for_status()
            .json()
        )
    token = response.get("access_token")
    if response.get("token_type", "").lower() != "bearer" or not token:
        raise ValueError("Invalid Jira OAuth token response")
    return httpx.Client(
        base_url=f"https://api.atlassian.com/ex/jira/{cloud}/rest/api/3/",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
        transport=transport,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue")
    parser.add_argument("report", type=Path)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument(
        "--failure", action="store_true", help="Render a sanitized failed or blocked stage result"
    )
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    if args.failure:
        report = failure_notice(report)
    if not args.publish:
        print(json.dumps(render(report), indent=2, ensure_ascii=False))
    else:
        with reporter_client() as client:
            print(publish(client, args.issue, report, os.environ["JIRA_FACTORY_ACCOUNT_ID"]))
