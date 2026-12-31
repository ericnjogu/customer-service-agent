"""Loopback-only transport for the isolated Codex container."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from codex_review import ReviewPaused, review


class Handler(BaseHTTPRequestHandler):
    """Serve review requests on the pod's loopback interface."""

    def do_POST(self):
        """Route a bounded review, advice or image request to the tool-disabled CLI."""
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/review" or not 1 <= size <= 1400000:
            self.send_error(400)
            return
        try:
            data = json.loads(self.rfile.read(size))
            prompt = data["prompt"]
            mode = data.get("mode", "review")
            if mode not in ("review", "architecture", "advice", "visual") or (
                mode == "visual" and not isinstance(data.get("image"), str)
            ):
                raise ValueError
            if not isinstance(prompt, str):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            self.send_error(400)
            return
        settings = json.loads(Path(__file__).with_name("stages.json").read_text())
        try:
            result = review(
                prompt,
                settings["architecture_review"],
                excerpts_only=True,
                mode=mode,
                image=data.get("image"),
            )
        except ReviewPaused as exc:
            result = {"paused": str(exc)}
        except ValueError:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 9123), Handler).serve_forever()
