"""Restrict OpenHands search and file viewing to the immutable source mount."""

import re
from pathlib import Path

from attachment_pages import folder, read_page
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from openhands.tools.file_editor.definition import FileEditorAction
from openhands.tools.file_editor.impl import FileEditorExecutor
from openhands.tools.grep.definition import GrepAction
from openhands.tools.grep.impl import GrepExecutor
from pydantic import Field
from reader_workspace import ROOT, SOURCE, ticket_source


class RepositoryAction(Action):
    """Search for a literal or inspect a source file by relative path."""

    attachment: str | None = Field(default=None, max_length=20)
    page: int = Field(default=1, ge=1)
    search: str | None = Field(default=None, min_length=1, max_length=160)
    path: str | None = Field(default=None, max_length=512)
    start: int = Field(default=1, ge=1)
    end: int | None = Field(default=None, ge=1)


class RepositoryObservation(Observation):
    """Bounded, untrusted repository evidence."""


class RepositoryExecutor(ToolExecutor):
    """Expose native executors without arbitrary paths or edit commands."""

    def __init__(self, repo, evidence=None):
        """Refuse unrelated workspaces and stale bundle revisions."""
        if (
            repo.parent != ROOT
            or not re.fullmatch("[0-9a-f]{40}", repo.name)
            or not (repo / ".git").is_dir()
        ):
            raise ValueError("Missing or mismatched factory checkout")
        self.evidence = evidence
        self.repo = repo
        self.grep = GrepExecutor(str(repo))
        self.viewer = FileEditorExecutor(str(repo))

    def __call__(self, action, conversation=None):
        """Search source directories only or return numbered lines from a single file."""
        if action.attachment is not None:
            try:
                if self.evidence is None or action.path or action.search:
                    raise ValueError
                text = read_page(self.evidence, action.attachment, action.page)
                return RepositoryObservation.from_text(text="Untrusted attachment data:\n" + text)
            except (OSError, ValueError):
                return RepositoryObservation.from_text(text="Attachment unavailable", is_error=True)
        if action.search and not action.path:
            matches = []
            for folder in ("app", "tests", "web"):
                result = self.grep(
                    GrepAction(pattern=re.escape(action.search), path=str(self.repo / folder))
                )
                if result.is_error:
                    return RepositoryObservation.from_text(text="Search failed", is_error=True)
                matches.extend(str(Path(p).relative_to(self.repo)) for p in result.matches)
            return RepositoryObservation.from_text(
                text="\n".join(matches[:100])[:24000] or "No matches"
            )
        if action.path and not action.search and SOURCE.fullmatch(action.path):
            path = (self.repo / action.path).resolve()
            if (
                path.is_relative_to(self.repo)
                and path.is_file()
                and all(not p.startswith(".") for p in action.path.split("/"))
            ):
                end = min(action.end or action.start + 149, action.start + 149)
                result = self.viewer(
                    FileEditorAction(command="view", path=str(path), view_range=[action.start, end])
                )
                return RepositoryObservation.from_text(
                    text=result.text[:24000], is_error=result.is_error
                )
        return RepositoryObservation.from_text(
            text="Specify a search or an approved relative source path.", is_error=True
        )


class RepositoryTool(ToolDefinition[RepositoryAction, RepositoryObservation]):
    """OpenHands reader profile capability."""

    @classmethod
    def create(cls, conv_state):
        """Bind to the current conversation's revision at launch."""
        directory = Path(conv_state.workspace.working_dir)
        repo = directory if directory.parent == ROOT else ticket_source(directory)
        snapshot = getattr(conv_state, "tags", {}).get("evidence")
        evidence = folder(directory.parent, directory.name, snapshot) if snapshot else None
        return [
            cls(
                description=(
                    "Supply search to find files containing literal text, or path to view "
                    "a relative source file with optional start and end lines (up to 150). "
                    "For ticket evidence supply attachment (index or ID) and page."
                ),
                action_type=RepositoryAction,
                observation_type=RepositoryObservation,
                annotations=ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, openWorldHint=False
                ),
                executor=RepositoryExecutor(repo, evidence),
            )
        ]


register_tool(RepositoryTool.name, RepositoryTool)
