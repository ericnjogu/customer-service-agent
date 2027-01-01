import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

import run_stage  # noqa: E402


def finished_event(message="Evidence-based report"):
    """Build a finish event with separate private reasoning to test report isolation."""
    return run_stage.ActionEvent.model_construct(
        action=run_stage.FinishAction(message=message),
        thought=["Private reasoning must not be published"],
    )


@pytest.mark.parametrize("status", ["finished", "error", "paused"])
def test_stage_closes_remote_session_and_rejects_incomplete_work(monkeypatch, status, capsys):
    """Check reader instructions, remote limits, session cleanup and incomplete results."""
    calls = []

    class Conversation:
        """Model the remote conversation lifecycle with a controlled execution status."""

        def __init__(self, workspace, request, **kwargs):
            """Validate the requested profile and resource limits before simulating a run."""
            kwargs = request.model_dump()
            self.state = SimpleNamespace(execution_status=SimpleNamespace(value=status), events=[])
            assert kwargs["max_budget_per_run"] == 0.15
            assert kwargs["max_iterations"] == 12
            assert kwargs["stuck_detection"]
            assert request.agent_launch_additions.selected_llm_profile_ref == "haiku"
            assert request.agent is None
            if status == "finished":
                assert workspace["working_dir"] == "/workspace/SCRUM-9"
                assert request.tags["jira"] == "SCRUM-9"
                assert request.tags["revision"] == "a" * 40
            else:
                assert workspace["working_dir"].startswith("/factory-source/")
            assert request.workspace.working_dir == workspace["working_dir"]

        def send_message(self, prompt):
            """Capture the prompt for assertions about stage instructions."""
            calls.append(("send", prompt))

        def run(self):
            """Emit a complete report independently of the simulated execution status."""
            self.state.events.append(
                finished_event(
                    json.dumps(
                        dict(
                            outcome="success",
                            summary="Reviewed",
                            evidence="app/models.py",
                            blocker="",
                        )
                    )
                )
            )
            calls.append("run")

        def close(self):
            """Record cleanup so tests can detect leaked sessions."""
            calls.append("close")

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    for key in ["OPENHANDS_RUNTIME_URL", "OPENHANDS_RUNTIME_API_KEY"]:
        monkeypatch.setenv(key, "test-only")
    monkeypatch.setattr(run_stage, "RemoteWorkspace", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        run_stage,
        "resource",
        lambda w, path: {
            "agent-profiles/factory-reader": {
                "profile": dict(
                    id=str(uuid4()),
                    agent_kind="openhands",
                    tools=[{"name": "repository"}],
                    mcp_server_refs=[],
                    integration_refs=[],
                    secret_refs=[],
                    public_skills=[],
                    available_llm_profile_refs=["haiku"],
                )
            },
            "profiles": {
                "profiles": [
                    dict(
                        name="haiku",
                        api_key_set=True,
                        provider_connection_broken=False,
                        model="openrouter/test",
                    )
                ]
            },
        }[path],
    )
    monkeypatch.setattr(run_stage.RemoteConversation, "create", Conversation)
    if status == "finished":
        monkeypatch.setenv("FACTORY_SOURCE_REVISION", "a" * 40)
        registrations = []

        def register(workspace, key, revision):
            """Capture the exact workspace bound to the conversation."""
            registrations.append((workspace["working_dir"], key, revision))

        monkeypatch.setattr(run_stage, "register_workspace", register)
        result = run_stage.remote(
            "triage", "Task", uuid4(), run_stage.stage_config("triage"), "HEAD", [], "SCRUM-9"
        )
        assert registrations == [("/workspace/SCRUM-9", "SCRUM-9", "a" * 40)]
        assert result["outcome"] == "success"
    else:
        with pytest.raises(SystemExit):
            run_stage.run_stage("triage", "Task", uuid4())
    assert calls[0][0] == "send"
    assert "Current stage: triage" in calls[0][1]
    assert "Available files:" in calls[0][1]
    assert "Issue and supporting data:\nTask" in calls[0][1]
    if status != "finished":
        assert json.loads(capsys.readouterr().out)["outcome"] == "failed"
    assert calls[1:] == ["run", "close"]


def test_report_contains_only_explicit_finish_message():
    """Ensure only the explicit finish message reaches the report."""
    assert run_stage.final_report([object(), finished_event()]) == "Evidence-based report"


@pytest.mark.parametrize("events", [[], [object()], [finished_event(" ")]])
def test_missing_final_report_is_not_success(events):
    """Treat a missing terminal report as incomplete work."""
    with pytest.raises(RuntimeError, match="without an explicit final report"):
        run_stage.final_report(events)


def test_terminal_assistant_message_excludes_reasoning_and_stale_answers():
    """Ignore stale responses and private reasoning when selecting the final message."""
    from openhands.sdk.llm import Message, TextContent

    reply = run_stage.MessageEvent(
        source="agent",
        llm_message=Message(
            role="assistant", content=[TextContent(text="Plan")], reasoning_content="private"
        ),
    )
    assert run_stage.final_report([finished_event(), reply]) == "Plan"
    user = run_stage.MessageEvent(
        source="user", llm_message=Message(role="user", content=[TextContent(text="Again")])
    )
    with pytest.raises(RuntimeError):
        run_stage.final_report([reply, user])


def test_snapshot_is_pinned_and_restricted():
    """Check source allowlists and isolation from uncommitted changes."""
    from stage_context import snapshot

    revision = run_stage.git("rev-parse", "HEAD").strip()
    assert "tenant_memberships" in snapshot("tenant_memberships", revision)
    assert "import" in snapshot("", revision, ["app/models.py:1-10"])
    for spec in (
        "local-docs/private.py",
        "app/../../secret.py",
        "app/models.py:9-1",
        "gitops/production/secrets/software-factory.enc.yaml",
    ):
        with pytest.raises(ValueError):
            snapshot("", revision, [spec])


def test_terminal_refusal_is_not_success():
    """Ensure an assistant refusal cannot advance the workflow."""
    assert run_stage.outcome("I cannot complete this task")["outcome"] == "failed"
    for status in ("blocked", "needs_input", "failed", "success"):
        result = run_stage.outcome(
            json.dumps(
                dict(outcome=status, summary="Incomplete", evidence="", blocker="Need source")
            )
        )
        assert result["outcome"] == ("blocked" if status == "success" else status)


def test_iteration_limit_is_sanitized(monkeypatch, capsys):
    """Check that iteration exhaustion yields a safe failure reason."""

    def interrupted(*args):
        """Simulate a runtime interruption without starting a remote conversation."""
        raise run_stage.ConversationRunError(
            uuid4(),
            RuntimeError("secret"),
            conversation_error=SimpleNamespace(code="MaxIterationsReached"),
        )

    monkeypatch.setattr(run_stage, "remote", interrupted)
    with pytest.raises(SystemExit) as exc:
        run_stage.run_stage("planning", "Task", uuid4())
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "secret" not in output
    assert json.loads(output)["reason"] == "iteration_limit"


@pytest.mark.parametrize(
    "change",
    [
        {"api_key_set": False},
        {"provider_connection_broken": True},
        {"name": "other"},
        {"model": "unexpected/model"},
    ],
)
def test_unusable_profile_never_falls_back_to_canvas_default(monkeypatch, change):
    """Prevent missing credentials from silently switching the selected model."""
    item = dict(
        name="haiku", api_key_set=True, provider_connection_broken=False, model="openrouter/test"
    )
    monkeypatch.setattr(run_stage, "resource", lambda *_: {"profiles": [item | change]})
    with pytest.raises(ValueError, match="unavailable"):
        run_stage.profile_model(None, "haiku")


def test_reader_rejects_terminal_access(monkeypatch):
    """Restrict read-only stages to their permitted tools."""
    monkeypatch.setenv("OPENHANDS_RUNTIME_URL", "test-only")
    monkeypatch.setenv("OPENHANDS_RUNTIME_API_KEY", "test-only")
    monkeypatch.setattr(run_stage, "RemoteWorkspace", lambda **kwargs: None)
    monkeypatch.setattr(
        run_stage,
        "resource",
        lambda *_: {"profile": {"agent_kind": "openhands", "tools": [{"name": "terminal"}]}},
    )
    with pytest.raises(ValueError, match="capabilities"):
        run_stage.remote(
            "planning", "Task", uuid4(), run_stage.stage_config("planning"), "HEAD", []
        )
