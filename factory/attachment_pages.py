"""Page through extracted evidence without exposing paths or Jira credentials."""

import re
from pathlib import Path

PAGE = 16000
STORE = Path("/work/evidence")


def folder(root, key, snapshot):
    """Derive a per-ticket directory from validated coordinator identifiers."""
    if not re.fullmatch(r"SCRUM-[1-9][0-9]{0,18}", key) or not re.fullmatch(
        "[a-f0-9]{32}", snapshot
    ):
        raise ValueError("Invalid attachment snapshot")
    return root / f".evidence-{key}-{snapshot}"


def read_page(directory, attachment, page=1):
    """Serve a bounded index or extracted detail page from the current snapshot only."""
    if not isinstance(attachment, str) or not re.fullmatch("index|[0-9]{1,20}", attachment):
        raise ValueError("Invalid attachment ID")
    if type(page) is not int or not 1 <= page <= 10**9:
        raise ValueError("Invalid page")
    path = directory / attachment
    if path.resolve() != path or not path.is_file():
        raise ValueError("Unavailable attachment")
    with path.open("rb") as stream:
        stream.seek((page - 1) * PAGE)
        # Keep UTF-8 characters that straddle a boundary on the preceding page.
        data = stream.read(PAGE + 4)
    if not data:
        raise ValueError("Unavailable page")
    end = PAGE
    while end < len(data) and data[end] & 192 == 128:
        end += 1
    more = f"\nNext page: {page + 1}" if len(data) > end else ""
    return data[:end].decode("utf8", errors="ignore") + more
