"""Add factory statuses to the existing team-managed workflow without migration."""

import argparse
import os
from uuid import uuid4

import httpx

STATUSES = {
    "Ready for agent": "TODO",
    "Agent triage": "IN_PROGRESS",
    "Agent planning": "IN_PROGRESS",
    "Agent coding": "IN_PROGRESS",
    "Agent review": "IN_PROGRESS",
    "Agent QA": "IN_PROGRESS",
    "Needs input": "IN_PROGRESS",
    "Agent blocked": "IN_PROGRESS",
    "Ready for merge": "IN_PROGRESS",
}


def build_update(current: dict) -> dict | None:
    """Add missing stages without changing the existing project workflow version."""
    if len(current["workflows"]) != 1:
        raise ValueError("Expected exactly one workflow; inspect project configuration")
    workflow = current["workflows"][0]
    if workflow["scope"]["type"] != "PROJECT" or not workflow["isEditable"]:
        raise ValueError("Only editable project-scoped workflows are supported")
    statuses = [dict(s) for s in current["statuses"]]
    known = {s["name"] for s in statuses}
    missing = {name: category for name, category in STATUSES.items() if name not in known}
    if not missing:
        return None
    updated = {
        key: workflow[key]
        for key in ("id", "description", "version", "startPointLayout", "statuses", "transitions")
    }
    updated["statuses"] = list(updated["statuses"])
    updated["transitions"] = list(updated["transitions"])
    updated["changeSummary"] = (
        "Add opt-in software factory stages; preserve existing statuses and issues"
    )
    next_id = max(int(t["id"]) for t in updated["transitions"]) + 10
    for name, category in missing.items():
        reference = str(uuid4())
        statuses.append({"name": name, "statusCategory": category, "statusReference": reference})
        updated["statuses"].append({"statusReference": reference, "layout": {}, "properties": {}})
        updated["transitions"].append(
            {
                "id": str(next_id),
                "type": "GLOBAL",
                "toStatusReference": reference,
                "name": name,
                "description": "",
                "actions": [],
                "validators": [],
                "triggers": [],
                "properties": {},
                "links": [],
            }
        )
        next_id += 10
    return {"statuses": statuses, "workflows": [updated]}


def main(apply: bool) -> None:
    """Validate the proposed SCRUM workflow and submit it only when explicitly requested."""
    with httpx.Client(
        base_url=os.environ.get("JIRA_URL", "https://ristoh.atlassian.net"),
        auth=(os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"]),
        timeout=30,
    ) as client:
        response = client.post(
            "/rest/api/3/workflows",
            json={"projectAndIssueTypes": [{"projectId": "10000", "issueTypeId": "10003"}]},
        )
        response.raise_for_status()
        payload = build_update(response.json())
        if payload is None:
            print("Factory statuses already present")
            return
        validation = client.post(
            "/rest/api/3/workflows/update/validation", json={"payload": payload}
        )
        validation.raise_for_status()
        print("Validation:", validation.json())
        # A 200 response may contain validation errors: require the caller to
        # inspect the result rather than treating HTTP success as approval.
        if validation.json().get("errors"):
            raise ValueError("Jira rejected workflow validation")
        if apply:
            result = client.post("/rest/api/3/workflows/update", json=payload)
            result.raise_for_status()
            print("Workflow update accepted:", result.status_code)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    main(parser.parse_args().apply)
