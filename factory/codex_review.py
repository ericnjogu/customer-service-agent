"""Run the ChatGPT-authenticated Codex CLI in the reviewer container or a manual checkout."""

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] if "__file__" in globals() else Path.cwd()

FIELDS = ["evidence", "alternatives", "recommendation", "tradeoffs", "tests", "blockers"]
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", *FIELDS],
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "changes_requested", "needs_input"]},
        **{key: {"type": "string"} for key in FIELDS},
    },
}


class ReviewPaused(Exception):
    """Pause review when login, execution or verdict validation fails."""

    pass


def review(prompt, settings, *, excerpts_only=False, mode="review", image=None):
    """Limit CLI credentials and validate the verdict against the requested mode."""
    verdicts = {
        "review": SCHEMA["properties"]["verdict"]["enum"],
        "architecture": ["approve", "changes_requested", "needs_input", "request_sources"],
        "advice": ["resolved", "needs_input", "request_sources"],
        "visual": ["described", "needs_input"],
    }[mode]
    env = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "USER", "LANG", "TMPDIR", "CODEX_HOME")
        if k in os.environ
    }
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        schema, output = folder / "schema.json", folder / "report.json"
        contract = {
            **SCHEMA,
            "properties": {**SCHEMA["properties"], "verdict": {"type": "string", "enum": verdicts}},
        }
        schema.write_text(json.dumps(contract))
        images = []
        if mode == "visual":
            data = base64.b64decode(image, validate=True)
            if not data.startswith(b"\xff\xd8") or len(data) > 800000:
                raise ReviewPaused("invalid_image")
            path = folder / "frames.jpg"
            path.write_bytes(data)
            images = ["--image", str(path)]
        try:
            login = subprocess.run(
                ["codex", "login", "status"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                cwd=folder,
            )
            if login.returncode or "Logged in using ChatGPT" not in login.stdout + login.stderr:
                raise ReviewPaused("chatgpt_login_required")
            result = subprocess.run(
                [
                    "codex",
                    "-a",
                    "never",
                    *(
                        [
                            "--disable",
                            "shell_tool",
                            "--disable",
                            "unified_exec",
                            "--disable",
                            "code_mode_host",
                        ]
                        if excerpts_only
                        else []
                    ),
                    "exec",
                    *(["--skip-git-repo-check"] if excerpts_only else []),
                    "--sandbox",
                    "read-only",
                    "--ephemeral",
                    "--ignore-user-config",
                    "--no-read-memories",
                    "--no-subagents",
                    "--web-search",
                    "disabled",
                    "--model",
                    settings["model"],
                    *images,
                    "--output-schema",
                    str(schema),
                    "-o",
                    str(output),
                    "-",
                ],
                input=prompt,
                env=env,
                capture_output=True,
                text=True,
                cwd=folder if excerpts_only else ROOT,
                timeout=settings["timeout"],
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReviewPaused("cli_unavailable_or_timeout") from exc
        if result.returncode:
            error = result.stderr.lower()
            if any(word in error for word in ("usage limit", "rate limit", "quota")):
                raise ReviewPaused("usage_limit")
            if "unauthorized" in error or "login required" in error:
                raise ReviewPaused("chatgpt_login_required")
            raise ReviewPaused("codex_failed")
        try:
            report = json.loads(output.read_text())
        except (OSError, ValueError) as exc:
            raise ReviewPaused("invalid_report") from exc
        if (
            not isinstance(report, dict)
            or set(report) != set(SCHEMA["required"])
            or report["verdict"] not in verdicts
            or not all(isinstance(report[k], str) and report[k].strip() for k in FIELDS)
        ):
            raise ReviewPaused("invalid_report")
        if (
            report["verdict"] in ("approve", "resolved")
            and report["blockers"].strip().lower() != "none"
        ):
            raise ReviewPaused("contradictory_report")
        return report


def cluster_review(prompt, settings):
    """Trusted operator transport. No kubectl access is granted to agents."""
    command = [
        "kubectl",
        "--kubeconfig",
        str(ROOT / "local-docs/production-kubeconfig"),
        "--server=https://127.0.0.1:16443",
        "-n",
        "software-factory",
        "exec",
        "-i",
        "deployment/codex-reviewer",
        "-c",
        "reviewer",
        "--",
        "flock",
        "-n",
        "/tmp/reviewer.lock",
        "python",
        "-I",
        "-c",
        Path(__file__).read_text(),
    ]
    try:
        result = subprocess.run(
            command,
            input=json.dumps({"prompt": prompt, "settings": settings}),
            text=True,
            capture_output=True,
            timeout=settings["timeout"] + 45,
            cwd=ROOT,
        )
        if result.returncode:
            raise ReviewPaused("cluster_unavailable_or_busy")
        response = json.loads(result.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        raise ReviewPaused("cluster_unavailable_or_timeout") from exc
    if "paused" in response:
        raise ReviewPaused(response["paused"])
    return response["report"]


if __name__ == "__main__":
    request = json.load(sys.stdin)
    try:
        print(
            json.dumps(
                {"report": review(request["prompt"], request["settings"], excerpts_only=True)}
            )
        )
    except ReviewPaused as exc:
        print(json.dumps({"paused": str(exc)}))
