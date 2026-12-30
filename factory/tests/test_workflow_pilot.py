import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
import workflow_pilot as pilot  # noqa: E402
from openhands.sdk.subagent import get_agent_factory  # noqa: E402
from openhands.tools.workflow import WorkflowContext  # noqa: E402
from openhands.tools.workflow.impl import execute_workflow_script  # noqa: E402


def test_native_workflow_dispatch_and_no_implicit_resume():
    """Exercise SDK child dispatch and ensure the pilot never resumes implicitly."""
    calls = []

    class Tasks:
        """Record the pilot's delegated task without launching a model."""

        def start_task(self, **params):
            """Return a controlled child result and capture dispatch arguments."""
            calls.append(params)
            return SimpleNamespace(error=None, result="review")

        def close(self):
            """Satisfy the SDK cleanup contract without owning runtime resources."""
            pass

    context = WorkflowContext(object(), 1, manager=Tasks())
    try:
        assert (
            execute_workflow_script(
                "async def main(wf):\n"
                "    return await wf.run_agent('SCRUM-1',subagent_type='pilot-planning')",
                context,
            )
            == "review"
        )
    finally:
        context.close()
    assert calls[0]["subagent_type"] == "pilot-planning"
    assert not calls[0].get("resume")


def test_independent_child_settings(monkeypatch):
    """Verify each child inherits its own stage limits and model."""
    for stage, model, budget in (
        ("triage", "openrouter/test/a", 0.15),
        ("planning", "openrouter/test/b", 0.25),
    ):
        monkeypatch.setattr(
            pilot,
            "stage_config",
            lambda _, model=model, budget=budget: dict(model=model, budget=budget, iterations=5),
        )
        definition = pilot.register(stage, model)
        factory = get_agent_factory(definition.name)
        child = factory.factory_func(pilot.LLM(model="openrouter/test/base"))
        assert child.llm.model == model
        assert factory.definition.max_budget_per_run == budget
        assert child.tools == []


def test_revision_limit_and_human_gate():
    """Limit revision attempts and stop at the human decision boundary."""
    success = {"outcome": "success"}
    revise = {"verdict": "changes_requested"}
    records = dict(triage=success, planning=success, architecture_review=revise)
    assert pilot.next_step(records) == "revision"
    records["revision"] = success
    assert pilot.next_step(records) == "second_review"
    records["second_review"] = revise
    assert pilot.next_step(records) == "stop"
    records["second_review"] = {"verdict": "approve"}
    assert pilot.next_step(records) == "awaiting_human_approval"
    records["planning"] = {"outcome": "blocked"}
    assert pilot.next_step(records) == "stop"


def test_restart_interruption_and_stale_revision(tmp_path, monkeypatch, capsys):
    """Reject interrupted or stale checkpoints before issuing another paid call."""
    monkeypatch.setattr(pilot, "git", lambda *args: "abc")
    (tmp_path / "triage.started").write_text(str(uuid4()))
    with pytest.raises(FileExistsError):
        pilot.pilot(tmp_path)
    for step in ("triage", "planning"):
        (tmp_path / f"{step}.json").write_text(
            json.dumps(
                dict(issue="SCRUM-1", revision="abc", step=step, result={"outcome": "success"})
            )
        )
    monkeypatch.setattr(pilot, "review", lambda *args: {"verdict": "approve"})
    pilot.pilot(tmp_path)
    pilot.pilot(tmp_path)
    assert capsys.readouterr().out.endswith("awaiting_human_approval\n")
    monkeypatch.setattr(pilot, "git", lambda *args: "def")
    with pytest.raises(ValueError, match="Stale"):
        pilot.pilot(tmp_path)


def test_model_override_cannot_mix_runs(tmp_path, monkeypatch):
    """Prevent a change of comparison model within a checkpoint directory."""
    monkeypatch.setattr(pilot, "git", lambda *args: "abc")
    (tmp_path / "triage.json").write_text(
        json.dumps(
            dict(
                issue="SCRUM-1",
                revision="abc",
                step="triage",
                model_override="openrouter/one/model",
                result={"outcome": "success"},
            )
        )
    )
    with pytest.raises(ValueError, match="Stale"):
        pilot.pilot(tmp_path, "openrouter/two/model")
