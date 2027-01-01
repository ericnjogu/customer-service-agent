"""Install only reviewed source files into the runtime's ephemeral Git checkout."""

import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

SOURCE = re.compile(r"(?:app|tests|web/src|web/e2e)/[\w./-]+\.(?:py|js|jsx|ts|tsx|css)")
ROOT = Path("/factory-source")
WORKSPACE = Path("/workspace")
TICKET = re.compile(r"SCRUM-[1-9][0-9]{0,15}")


def initialize(bundle, root):
    """Build a clean same-UID snapshot and install the server extension outside Git."""
    revision = (bundle / "revision").read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Invalid bundle revision")
    repo = root / revision
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir()
    with tarfile.open(bundle / "source.tar.gz") as archive:
        for entry in archive:
            if entry.isdir():
                continue
            if not entry.isfile() or any(p.startswith(".") for p in entry.name.split("/")):
                continue
            if entry.name in (
                "factory/repository_tool.py",
                "factory/reader_workspace.py",
                "factory/attachment_pages.py",
            ):
                target = root / "plugin" / Path(entry.name).name
            elif SOURCE.fullmatch(entry.name):
                target = repo / entry.name
            else:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extractfile(entry).read())
    for name in ("app", "tests", "web/src"):
        if not (repo / name).is_dir():
            raise ValueError("Incomplete source bundle")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=local@localhost",
            "-c",
            "user.name=reader",
            "commit",
            "-qm",
            revision,
        ],
        cwd=repo,
        check=True,
    )
    return repo


def prepare_ticket(key, revision):
    """Publish one independent checkout per Jira key, preserving existing working files."""
    if not TICKET.fullmatch(key) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Invalid Jira ticket or revision")
    target = WORKSPACE / key
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=WORKSPACE) as temp:
            clone = Path(temp) / "checkout"
            shutil.copytree(ROOT / revision, clone)
            (clone / ".git/factory-revision").write_text(revision)
            clone.rename(target)
    if ticket_source(target) != ROOT / revision:
        raise ValueError("Workspace revision changed, operator review required")
    return target


def ticket_source(target):
    """Resolve the approved base independently of edits in a ticket's persistent checkout."""
    if target.parent != WORKSPACE or not TICKET.fullmatch(target.name) or target.is_symlink():
        raise ValueError("Invalid ticket workspace")
    marker = target / ".git/factory-revision"
    if marker.resolve() != marker or not marker.is_file():
        raise ValueError("Unmanaged ticket workspace")
    revision = marker.read_text()
    if not re.fullmatch("[0-9a-f]{40}", revision) or not (ROOT / revision / ".git").is_dir():
        raise ValueError("Stale ticket workspace")
    return ROOT / revision


if __name__ == "__main__":
    if len(sys.argv) == 1:
        initialize(Path("/bundle"), ROOT)
    else:
        prepare_ticket(*sys.argv[1:])
