"""Bounded read-only source material from a pinned coordinator commit."""

import re
import subprocess

from stage_instructions import ROOT

READ_ONLY = {"triage", "planning"}
SOURCE = re.compile(r"(?:app|tests|web/src|web/e2e)/[\w./-]+\.(?:py|js|jsx|ts|tsx|css)")
LIMIT = 24000


def git(*args):
    """Run Git at the trusted checkout root and return its text output."""
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def snapshot(task, revision, sources=()):
    """Select bounded excerpts from tracked files, prioritizing requested source ranges."""
    files = {
        path
        for line in git(
            "ls-tree", "-r", revision, "--", "app", "tests", "web/src", "web/e2e"
        ).splitlines()
        for mode, _, _, path in [line.split(maxsplit=3)]
        if mode in {"100644", "100755"} and SOURCE.fullmatch(path)
    }
    parts = []
    for spec in sources:
        name, sep, span = spec.partition(":")
        if name not in files or (sep and not re.fullmatch(r"[1-9]\d*-[1-9]\d*", span)):
            raise ValueError("Expected tracked source path or path:start-end")
        lines = git("show", f"{revision}:{name}").splitlines()
        start, end = map(int, span.split("-")) if sep else (1, len(lines))
        if not 1 <= start <= end <= len(lines):
            raise ValueError("Invalid source range")
        parts.append(f"{name}:{start}-{end}\n" + "\n".join(lines[start - 1 : end]))
        if len("\n".join(parts)) > LIMIT:
            raise ValueError("Select shorter source ranges")

    terms = sorted(
        set(re.findall(r"[a-z][a-z0-9_]{3,}", task.lower()))
        - set(
            "with from this that have should must when will only using user into "
            "current include need".split()
        )
    )[:48]
    if terms:
        matches = subprocess.run(
            [
                "git",
                "grep",
                "-n",
                "-I",
                "-i",
                "-E",
                "|".join(terms),
                revision,
                "--",
                "app",
                "tests",
                "web/src",
                "web/e2e",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if matches.returncode not in (0, 1):
            raise RuntimeError("Cannot read revision")
        ranked = []
        for line in matches.stdout.splitlines():
            _, name, num, body = line.split(":", 3)
            if name in files and len(body) < 300:
                score = sum(t in body.lower() for t in terms)
                ranked.append((-score, name, int(num)))
        seen = set()
        for _, name, num in sorted(ranked):
            if name in seen:
                continue
            lines = git("show", f"{revision}:{name}").splitlines()
            start = max(1, num - 8)
            chunk = f"{name}:{start}\n" + "\n".join(lines[start - 1 : num + 12])
            if len(chunk) > 2500 or len("\n".join([*parts, chunk])) > LIMIT:
                continue
            parts.append(chunk)
            seen.add(name)
            if len(seen) >= 10:
                break
    return "\n".join(parts) or "No matching sources. Report missing evidence as blocked."
