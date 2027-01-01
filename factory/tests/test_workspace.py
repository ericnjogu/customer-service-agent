"""Exercise the pinned OpenHands SDK without paid model calls or live services."""

import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import reader_workspace as reader
import repository_tool
import run_stage
from openhands.sdk.conversation.secret_registry import SecretRegistry
from openhands.sdk.llm import Message, TextContent
from openhands.sdk.tool import Tool
from openhands.sdk.tool.registry import resolve_tool
from openhands.tools.ask_oracle.definition import AskOracleAction, AskOracleTool
from repository_tool import RepositoryAction


def test_ticket_workspace_and_native_search(tmp_path, monkeypatch):
    """Reuse ticket checkouts, isolate edits and refuse expired or unmanaged sources."""
    root = tmp_path / "source"
    root.mkdir()
    storage = tmp_path / "workspace"
    storage.mkdir()
    monkeypatch.setattr(reader, "ROOT", root)
    monkeypatch.setattr(repository_tool, "ROOT", root)
    monkeypatch.setattr(reader, "WORKSPACE", storage)
    revision = "a" * 40
    (tmp_path / "revision").write_text(revision)
    fixture = tmp_path / "file"
    fixture.write_text("first\nsave_owner_membership()\nlast\n")
    with tarfile.open(tmp_path / "source.tar.gz", "w:gz") as archive:
        for name in ("app/example.py", "tests/example.py", "web/src/example.js", "private.py"):
            archive.add(fixture, arcname=name)
        link = tarfile.TarInfo("app/link.py")
        link.type = tarfile.SYMTYPE
        link.linkname = str(fixture)
        archive.addfile(link)
    base = reader.initialize(tmp_path, root)
    assert not (base / "app/link.py").exists() and not (base / "private.py").exists()
    one = reader.prepare_ticket("SCRUM-1", revision)
    two = reader.prepare_ticket("SCRUM-2", revision)
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=one) == b""
    (one / "app/example.py").write_text("private draft")
    assert reader.prepare_ticket("SCRUM-1", revision) == one
    assert (one / "app/example.py").read_text() == "private draft"
    assert (two / "app/example.py").read_text() == fixture.read_text()
    state = SimpleNamespace(workspace=SimpleNamespace(working_dir=str(one)))
    (tool,) = resolve_tool(Tool(name="repository"), state)
    evidence = storage / (".evidence-SCRUM-1-" + "c" * 32)
    evidence.mkdir()
    (evidence / "14").write_text("only this ticket")
    assert tool(RepositoryAction(attachment="14")).is_error
    state.tags = {"evidence": "c" * 32}
    (tool,) = resolve_tool(Tool(name="repository"), state)
    assert "only this ticket" in tool(RepositoryAction(attachment="14")).text
    state.workspace.working_dir = str(two)
    (other,) = resolve_tool(Tool(name="repository"), state)
    assert other(RepositoryAction(attachment="14")).is_error
    result = tool(RepositoryAction(search="save_owner_membership"))
    assert not result.is_error and "app/example.py" in result.text
    result = tool(RepositoryAction(path="app/example.py", start=2, end=2))
    assert "save_owner_membership" in result.text and "first" not in result.text
    for name in (
        "../SCRUM-2/app/example.py",
        "app/../../private.py",
        "/etc/passwd",
        ".git/config",
        "app/link.py",
    ):
        assert tool(RepositoryAction(path=name)).is_error
    with pytest.raises(ValueError):
        reader.prepare_ticket("SCRUM-1", "b" * 40)
    with pytest.raises(ValueError):
        reader.prepare_ticket("../SCRUM-1", revision)


def test_openhands_workspace_registration():
    """Register by path only after successful checkout creation."""
    workspace = Mock()
    workspace.execute_command.return_value = SimpleNamespace(exit_code=0, timeout_occurred=False)
    item = dict(path="/workspace/SCRUM-9", id="/workspace/SCRUM-9", name="SCRUM-9")
    workspace.client.post.return_value.json.return_value = {"workspaces": [item]}
    run_stage.register_workspace(workspace, "SCRUM-9", "a" * 40)
    workspace.client.post.assert_called_once_with("/api/workspaces", json={"workspaces": [item]})
    with pytest.raises(ValueError):
        run_stage.register_workspace(workspace, "SCRUM-9; exit", "a" * 40)
    workspace.execute_command.return_value.exit_code = 1
    with pytest.raises(RuntimeError):
        run_stage.register_workspace(workspace, "SCRUM-9", "a" * 40)
    assert workspace.client.post.call_count == 1


def test_sdk_oracle_contract():
    """Check native second opinions, explicit context and absent-profile behavior."""
    conversation = Mock()
    conversation.state.secret_registry = SecretRegistry()
    llm = conversation.get_or_create_profile_llm.return_value
    llm.generate.return_value.message = Message(
        role="assistant", content=[TextContent(text="Use the existing model")]
    )
    (tool,) = AskOracleTool.create()
    action = AskOracleAction(question="Which model?", context="shared evidence")
    assert tool(action, conversation).text == "Use the existing model"
    conversation.get_or_create_profile_llm.assert_called_once_with(
        profile_name="oracle", usage_id="oracle:oracle"
    )
    call = llm.generate.call_args.kwargs
    assert call["store"] is False
    system, question = call["messages"]
    assert system.role == "system" and "shared evidence" in question.content[0].text
    conversation.get_or_create_profile_llm.side_effect = FileNotFoundError()
    assert tool(action, conversation).is_error
    llm.generate.assert_called_once()


def test_evidence_transfer_is_scoped_and_reused(monkeypatch, tmp_path):
    """Retry incomplete uploads and reuse the extracted snapshot across conversations."""
    from attachment_pages import folder

    monkeypatch.setattr(run_stage, "STORE", tmp_path)
    snapshot = "b" * 32
    path = folder(tmp_path, "SCRUM-5", snapshot)
    path.mkdir()
    (path / "index").write_text("notes")
    workspace = Mock()
    result = workspace.file_upload.return_value
    result.success = False
    with pytest.raises(RuntimeError):
        run_stage.upload_evidence(workspace, "SCRUM-5", snapshot)
    result.success = True
    result.file_size = 5
    for _ in range(2):
        run_stage.upload_evidence(workspace, "SCRUM-5", snapshot)
    assert workspace.file_upload.call_count == 2
    assert (
        workspace.file_upload.call_args.args[1]
        == folder(reader.WORKSPACE, "SCRUM-5", snapshot) / "index"
    )
