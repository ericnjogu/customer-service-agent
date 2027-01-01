"""Synchronize factory-owned Canvas profiles through the Agent Server API."""

import json
import os
import urllib.request


def request(path, method="GET", **body):
    """Send an authenticated JSON request to the OpenHands Agent Server."""
    req = urllib.request.Request(
        os.environ["OPENHANDS_RUNTIME_URL"].rstrip("/") + "/api/" + path,
        headers={
            "X-Session-API-Key": os.environ["OPENHANDS_RUNTIME_API_KEY"],
            "Content-Type": "application/json",
        },
        method=method,
        data=json.dumps(body).encode() if method != "GET" else None,
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.loads(response.read() or "null")


def sync(config):
    """Refresh the factory provider and profiles without taking over unrelated connections."""
    models = config["models"]
    default = config["default"]
    if default not in models or not all(name.isascii() and name.isalnum() for name in models):
        raise ValueError("Invalid Canvas profile names or default")
    path = "llm/provider-connections"
    label = "Factory OpenRouter"
    matches = [c for c in request(path) if c["display_name"] == label]
    if len(matches) > 1 or any(c["provider"] != "openrouter" or c["base_url"] for c in matches):
        raise ValueError("Unexpected Factory OpenRouter connection")
    connection = matches[0]["id"] if matches else None
    profiles = request("profiles")
    for profile in profiles["profiles"]:
        if profile["name"] in models and (
            not connection or profile["provider_connection_id"] != connection
        ):
            raise ValueError("Canvas profile already belongs to another provider")
    key = os.environ["OPENROUTER_API_KEY"]
    if connection:
        request(f"{path}/{connection}", "PATCH", api_key=key)
    else:
        connection = request(path, "POST", provider="openrouter", display_name=label, api_key=key)[
            "id"
        ]
    for name, model in models.items():
        request(
            f"profiles/{name}",
            "POST",
            llm={"model": model, "provider_connection_id": connection, "max_output_tokens": 4096},
            include_secrets=False,
        )
    for name, tools in {
        "factory-reader": ["repository"],
        "factory-worker": ["terminal", "file_editor", "task_tracker"],
    }.items():
        request(
            "agent-profiles/" + name,
            "POST",
            name=name,
            agent_kind="openhands",
            llm_profile_ref=default,
            available_llm_profile_refs=list(models),
            tools=[{"name": tool} for tool in tools],
            mcp_server_refs=[],
            integration_refs=[],
            secret_refs=[],
            public_skills=[],
        )
    request(f"profiles/{default}/activate", "POST")


if __name__ == "__main__":
    sync(json.loads(os.environ["CANVAS_PROFILES"]))
