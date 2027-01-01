"""Factory evidence, advisory and isolation checks with no paid calls."""

import base64
import io
import tempfile
from uuid import uuid4

import adviser
import httpx
import issue_context
import launcher
import pytest
from attachment_pages import PAGE, folder, read_page
from PIL import Image
from stage_context import git, read_sources


def test_source_access_is_pinned_and_bounded():
    """Allow literal search and targeted reads, excluding working files and private paths."""
    rev = git("rev-parse", "HEAD").strip()
    result = read_sources({"search": ["save_owner_membership"], "read": ["app/models.py:1-4"]}, rev)
    assert "app/onboarding_jobs.py:" in result and "app/models.py:1-4" in result
    assert "No matches" in read_sources({"search": ["save_owner_.*bership"]}, rev)
    for name in ("local-docs/private.py", "app/../AGENTS.md", "app/models.py:0-2", "/etc/passwd"):
        assert "Unavailable" in read_sources({"read": [name]}, rev)
    assert "Invalid" in read_sources({"read": ["app/models.py"] * 7}, rev)


def test_codex_receives_shared_rules_and_can_request_sources(monkeypatch):
    """Resolve adviser evidence requests from the same Git snapshot as the planner."""
    prompts = []

    def respond(mode, prompt):
        """Require one extra search and then return advice."""
        assert mode == "advice"
        prompts.append(prompt)
        if len(prompts) == 1:
            return dict(verdict="request_sources", evidence='{"search":["save_owner_membership"]}')
        return dict(verdict="resolved")

    monkeypatch.setattr(adviser, "ask_codex", respond)
    assert adviser.consult({"brief": "task"}, "question", advice=True)["verdict"] == "resolved"
    assert "Dashboard authentication" in prompts[0]
    assert "app/onboarding_jobs.py:" in prompts[1]


@pytest.mark.parametrize("verdict", ["resolved", "needs_input", "approve", "unavailable"])
def test_adviser_cannot_grant_approval(monkeypatch, verdict):
    """Retry once on full guidance, otherwise preserve human input and approval boundaries."""
    run = str(uuid4())
    state = dict(
        run=run,
        stage="planning",
        brief="Task",
        history=[],
        answers_count=0,
        revision="a" * 40,
        review_model="codex",
    )
    result = dict(outcome="needs_input", report=dict(summary="Plan", blocker="Original question"))
    calls = []

    def consult(*args, **kwargs):
        """Simulate full, partial, unavailable and invalid advisory verdicts."""
        if verdict == "unavailable":
            raise httpx.ReadTimeout("private")
        return dict(
            verdict=verdict,
            evidence="file",
            recommendation="use current records",
            blockers="Which policy?" if verdict == "needs_input" else "None",
        )

    def execute(s):
        """Return a second question to ensure advisory recursion stops."""
        calls.append(s["run"])
        assert s["history"][-1]["technical_advice"]["recommendation"] == "use current records"
        return dict(outcome="needs_input", report=dict(summary="Revised", blocker="Unresolved"))

    monkeypatch.setattr(adviser, "consult", consult)
    report = launcher.summarize(state, adviser.clarify(state, result, execute))
    assert report["action"] == "clarify" and "private" not in str(report)
    assert state["answers_count"] == 0
    if verdict == "resolved":
        assert calls == [state["run"]] and state["run"] != run
        assert "Unresolved" in report["decision"]
    else:
        assert not calls and state["run"] == run
        assert ("Which policy?" if verdict == "needs_input" else "Original question") in report[
            "decision"
        ]


def test_context_links_and_automatic_attachments(monkeypatch, tmp_path):
    """Read every selected attachment once without comments and exclude restricted links."""
    paths = []

    def handler(req):
        """Serve the permitted Jira API paths only."""
        assert req.url.host == "jira.invalid"
        paths.append(req.url.path)
        if "attachment/content" in req.url.path:
            assert req.url.params["redirect"] == "false"
            return httpx.Response(200, content=b"hello")
        key = req.url.path.split("/")[-1]
        return httpx.Response(
            200,
            json=dict(
                key=key,
                fields=dict(
                    summary="visible " + key,
                    security={"id": "restricted"} if key == "SCRUM-5" else None,
                ),
            ),
        )

    calls = []
    monkeypatch.setattr(issue_context, "STORE", tmp_path)

    def decode(kind, source, output):
        """Count processing calls for identical downloads."""
        calls.append(kind)
        output.write(b"details")

    monkeypatch.setattr(issue_context, "describe", decode)
    fields = dict(
        parent={"key": "SCRUM-3"},
        issuelinks=[{"inwardIssue": {"key": "SCRUM-5"}}],
        attachment=[
            dict(id=str(n), size=5, mimeType="text/plain", content="https://invalid")
            for n in range(14)
        ],
    )
    with httpx.Client(
        base_url="https://jira.invalid/", transport=httpx.MockTransport(handler)
    ) as client:
        value = issue_context.supporting_context(
            client,
            "SCRUM-1",
            fields,
            "SCRUM-2 OTHER-3",
            launcher.text,
        )
        state = dict(key="SCRUM-1", supporting_context=value)
        issue_context.attachments(client, state, fields["attachment"])
    assert "visible SCRUM-2" in value and "visible SCRUM-3" in value
    assert "visible SCRUM-5" not in value and "/attachment/content/0" in paths
    assert calls == ["text/plain"] and "details" in state["supporting_context"]
    assert "Attachment 13 duplicates attachment 0" in state["supporting_context"]


def describe(kind, data):
    """Exercise the streaming decoder using seekable temporary inputs."""
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(data)
        issue_context.describe(kind, source, output)
        output.seek(0)
        return output.read().decode()


def test_decoding_uses_stills_and_does_not_send_text_to_vision(monkeypatch):
    """Decode a synthetic PNG in the bounded subprocess and reject malformed media."""

    def visual(mode, prompt, image):
        """Check that the visual reviewer receives a normalized JPEG."""
        assert mode == "visual" and base64.b64decode(image).startswith(b"\xff\xd8")
        return {"verdict": "described", "recommendation": "Visible menu"}

    monkeypatch.setattr(issue_context, "ask_codex", visual)
    data = io.BytesIO()
    Image.new("RGB", (40, 40)).save(data, format="PNG")
    assert describe("image/png", data.getvalue()) == "Visible menu"
    assert describe("text/plain", b"notes") == "notes"
    with pytest.raises(issue_context.subprocess.CalledProcessError):
        describe("video/mp4", b"invalid")


def test_planning_retry_flows_into_review_without_human_approval(monkeypatch):
    """Use advice once, retain the first conversation ID and advance only to review."""
    run = str(uuid4())
    state = dict(
        key="SCRUM-1",
        brief="SCRUM-1 Task\n",
        revision="rev",
        phase="ready",
        stage="planning",
        run=run,
        history=[],
        target="Agent planning",
        answers_count=0,
        review_model="codex",
    )
    monkeypatch.setattr(
        launcher,
        "get",
        lambda *a, **kw: dict(
            key="SCRUM-1", fields=dict(summary="Task", status={"name": "Agent planning"})
        ),
    )
    monkeypatch.setattr(
        adviser,
        "consult",
        lambda *a, **kw: dict(
            verdict="resolved",
            evidence="app/models.py",
            recommendation="Read the existing model.",
            blockers="None",
        ),
    )
    replies = iter(
        [
            dict(outcome="needs_input", report={"blocker": "Where?", "summary": "Question"}),
            dict(outcome="success", report={"summary": "Revised plan", "evidence": "file"}),
        ]
    )
    monkeypatch.setattr(launcher, "execute", lambda s: next(replies))
    monkeypatch.setattr(launcher, "publish", lambda *a: "10")
    list(launcher.tick(None, state, "owner", "factory", "rev"))
    assert state["phase"] == "publish" and state["history"][0]["conversation"] == run
    assert "Codex advice" in state["message"]["summary"]
    list(launcher.tick(None, state, "owner", "factory", "rev"))
    assert state["stage"] == "architecture_review" and state["phase"] == "ready"
    assert state["source"] != run and state["answers_count"] == 0


def test_visual_sampling_reports_chronological_frames(monkeypatch):
    """Decode a synthetic MP4 with the worker and provide timestamps to the visual reviewer."""
    import av

    buf = io.BytesIO()
    with av.open(buf, "w", format="mp4") as clip:
        stream = clip.add_stream("mpeg4", rate=8)
        stream.codec_context.width = stream.codec_context.height = 64
        for n in range(16):
            frame = av.VideoFrame.from_image(Image.new("RGB", (64, 64), (n * 12, 0, 0)))
            clip.mux(stream.encode(frame))
        clip.mux(stream.encode())

    def visual(mode, prompt, image):
        """Check timestamp ordering and the dimensions of the contact sheet."""
        assert mode == "visual" and "0.0, 0.25, 0.5" in prompt
        assert Image.open(io.BytesIO(base64.b64decode(image))).size == (2048, 1024)
        return {"verdict": "described", "recommendation": "Color changes"}

    monkeypatch.setattr(issue_context, "ask_codex", visual)
    assert describe("video/mp4", buf.getvalue()) == "Color changes"


def test_attachment_redirect_cannot_forward_jira_token(monkeypatch, tmp_path):
    """Reject an external redirect before a second HTTP request can carry credentials."""

    def handler(req):
        """Model a redirect for a ticket attachment."""
        assert req.url.host == "jira.invalid"
        return httpx.Response(302, headers={"Location": "https://other.invalid"})

    fields = {"attachment": [dict(id="1", size=5, mimeType="text/plain")]}
    with httpx.Client(
        base_url="https://jira.invalid/",
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        monkeypatch.setattr(issue_context, "STORE", tmp_path)
        state = dict(key="SCRUM-1", supporting_context="")
        issue_context.attachments(client, state, fields["attachment"])
    assert "unavailable" in state["attachment_warning"]
    assert "other.invalid" not in state["supporting_context"]


def test_attachment_limits_paging_and_failures(tmp_path, monkeypatch):
    """Process beyond both old caps, constrain prompts and report gaps independently in Jira."""
    monkeypatch.setattr(issue_context, "STORE", tmp_path)
    monkeypatch.setattr(adviser, "STORE", tmp_path)
    monkeypatch.setattr(issue_context, "LIMIT", 20000)
    value = ("a" * (PAGE - 1) + "🙂 follow-up").encode()
    records = [dict(id=str(i), size=1, mimeType="text/plain") for i in range(10)]
    records.extend(
        [
            dict(id="10", size=2, mimeType="application/zip"),
            dict(id="11", size=20001, mimeType="text/plain"),
            dict(id="12", size=1, mimeType="text/plain"),
            dict(id="13", size=len(value), mimeType="text/plain"),
        ]
    )

    def respond(request):
        """Send a misreported oversized file before the valid last document."""
        identifier = request.url.path.split("/")[-1]
        assert identifier not in {"10", "11"}
        data = {"12": b"x" * 20001, "13": value}.get(identifier, identifier.encode())
        return httpx.Response(200, content=data)

    state = dict(
        key="SCRUM-1",
        supporting_context="",
        stage="triage",
        run=str(uuid4()),
        revision="a" * 40,
        brief="Task",
    )
    with httpx.Client(
        base_url="https://jira.invalid/", transport=httpx.MockTransport(respond)
    ) as client:
        issue_context.attachments(client, state, records)
    assert "follow-up" not in state["supporting_context"]
    summary = launcher.summarize(state, dict(outcome="success", report={"summary": "OK"}))
    assert "10 unsupported" in summary["summary"] and "11 empty" in summary["summary"]
    assert "12 unavailable" in summary["summary"]
    root = folder(tmp_path, "SCRUM-1", state["attachment_snapshot"])
    assert "🙂" in read_page(root, "13")
    assert "follow-up" in read_page(root, "13", 2)
    assert all((root / str(i)).exists() for i in range(10))
    with pytest.raises(ValueError):
        read_page(root, "../13")

    def codex(mode, prompt):
        """Request a detail page on a subsequent Codex turn."""
        if "Requested evidence" not in prompt:
            return dict(verdict="request_sources", evidence='{"attachment":"13","page":2}')
        assert "follow-up" in prompt
        return dict(verdict="resolved")

    monkeypatch.setattr(adviser, "ask_codex", codex)
    assert adviser.consult(state, "test", advice=True)["verdict"] == "resolved"


def test_pdf_extracts_late_pages():
    """Preserve text past the former five-page PDF cutoff for on-demand reads."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    pdf = PdfWriter()
    for _ in range(6):
        page = pdf.add_blank_page(width=200, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf (late requirement) Tj ET")
    page[NameObject("/Contents")] = stream
    data = io.BytesIO()
    pdf.write(data)
    assert "late requirement" in describe("application/pdf", data.getvalue())
