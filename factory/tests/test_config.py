import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import codex_review
import pytest
from stage_instructions import SKILLS


def test_stages_have_explicit_models_and_bounded_work():
    """Check the model selection and execution limits of each stage."""
    stages = json.loads((Path(__file__).parents[1] / "stages.json").read_text())
    assert stages.keys() == SKILLS.keys()
    for stage, config in stages.items():
        if stage in {"architecture_review", "review"}:
            assert config["engine"] == "codex"
            assert 0 < config["timeout"] <= 1800
        else:
            assert config["engine"] == "openhands"
            assert 0 < config["budget"] <= 5
            assert 0 < config["iterations"] <= 100
            assert config["profile"] == ("haiku" if stage in {"triage", "planning"} else "qwen")


@pytest.mark.parametrize(
    "case,code",
    [
        ("approve", 0),
        ("changes_requested", 3),
        ("needs_input", 3),
        ("quota", 2),
        ("api_key", 2),
        ("invalid", 2),
    ],
)
def test_local_review_gate(monkeypatch, capsys, case, code):
    """Exercise login failures, quota pauses and verdict exit codes without invoking Codex."""
    import run_stage

    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "never-forward")
    monkeypatch.setenv("JIRA_API_TOKEN", "never-forward")

    def invoke(args, **kwargs):
        """Simulate CLI responses and check that worker credentials stay private."""
        calls.append(args)
        assert "never-forward" not in kwargs["env"].values()
        if args[1] == "login":
            method = "API key" if case == "api_key" else "ChatGPT"
            return SimpleNamespace(returncode=0, stdout="", stderr=f"Logged in using {method}")
        assert args[args.index("--sandbox") + 1] == "read-only"
        assert "SCRUM-1" in kwargs["input"]
        if case == "quota":
            return SimpleNamespace(returncode=1, stderr="usage limit private data")
        report = {key: "None" for key in codex_review.FIELDS}
        report["verdict"] = case
        Path(args[args.index("-o") + 1]).write_text(json.dumps(report))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(codex_review.subprocess, "run", invoke)
    try:
        run_stage.run_stage("architecture_review", "Review proposal", uuid4())
    except SystemExit as exc:
        assert exc.code == code
    else:
        assert code == 0
    output = capsys.readouterr().out
    assert "private data" not in output
    assert len(calls) == (1 if case == "api_key" else 2)
    assert json.loads(output)["execution_status"] == ("paused" if code == 2 else "finished")


def test_headless_reviewer_limits_tools_and_uses_stdin(monkeypatch):
    """Verify that excerpt-only reviews run outside the checkout with execution tools disabled."""

    def invoke(args, **kwargs):
        """Capture CLI options and write a valid review without contacting the model."""
        if args[1] == "login":
            return SimpleNamespace(returncode=0, stdout="Logged in using ChatGPT", stderr="")
        assert "--skip-git-repo-check" in args
        assert {"shell_tool", "unified_exec", "code_mode_host"} <= set(args)
        assert kwargs["cwd"] != codex_review.ROOT
        assert kwargs["input"] == "review me"
        assert "OPENROUTER_API_KEY" not in kwargs["env"]
        data = {field: "None" for field in codex_review.FIELDS}
        data["verdict"] = "approve"
        Path(args[args.index("-o") + 1]).write_text(json.dumps(data))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(codex_review.subprocess, "run", invoke)
    result = codex_review.review("review me", {"model": "test", "timeout": 50}, excerpts_only=True)
    assert result["verdict"] == "approve"


def test_cluster_does_not_fall_back_to_laptop(monkeypatch):
    """Ensure a failed cluster review stops instead of consuming workstation credentials."""
    calls = []

    def invoke(args, **kwargs):
        """Simulate an unavailable Kubernetes reviewer and capture the attempted command."""
        calls.append(args)
        assert "deployment/codex-reviewer" in args
        assert "private task" not in " ".join(args)
        assert json.loads(kwargs["input"])["prompt"] == "private task"
        return SimpleNamespace(returncode=0, stdout='{"paused":"chatgpt_login_required"}')

    monkeypatch.setattr(codex_review.subprocess, "run", invoke)
    with pytest.raises(codex_review.ReviewPaused, match="chatgpt_login_required"):
        codex_review.cluster_review("private task", {"model": "test", "timeout": 50})
    assert len(calls) == 1
