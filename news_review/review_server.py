import re
from base64 import b64encode
from hashlib import sha256
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from .articles import canonical_url
from .reviews import (
    REVIEW_PATH,
    ReviewDecision,
    SummaryReview,
    get_summary_review,
    record_summary_decision,
)

SUBMIT_DECISION_SCRIPT = (
    'const submitDecision = () => document.getElementById("review-decision").submit();\n'
    'if (document.prerendering) {\n'
    '  document.addEventListener("prerenderingchange", submitDecision, { once: true });\n'
    '} else {\n'
    '  submitDecision();\n'
    '}'
)
SUBMIT_DECISION_HASH = b64encode(sha256(SUBMIT_DECISION_SCRIPT.encode("utf-8")).digest()).decode(
    "ascii"
)


class ReviewServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], database: Path) -> None:
        self.database = database
        super().__init__(address, ReviewHandler)


class ReviewHandler(BaseHTTPRequestHandler):
    server: ReviewServer
    timeout = 10
    decisions: ClassVar[dict[bytes, ReviewDecision]] = {
        b"decision=accepted": "accepted",
        b"decision=declined": "declined",
    }
    actions: ClassVar[dict[str, ReviewDecision]] = {
        "interested": "accepted",
        "not-interested": "declined",
    }

    def log_message(self, format: str, *args: object) -> None:
        """Keep private review URLs out of HTTP request logs."""

    def do_GET(self) -> None:
        match = REVIEW_PATH.fullmatch(self.path)
        if match is None:
            self.show_review(None)
            return
        review = get_summary_review(self.server.database, match[1])
        selected = self.actions[match[2]] if match[2] else None
        self.show_review(review, selected)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        match = REVIEW_PATH.fullmatch(self.path)
        if match is None:
            self.show_review(None)
            return
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get_content_type() != "application/x-www-form-urlencoded"
            or "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or re.fullmatch(r"[0-9]{1,2}", lengths[0]) is None
            or not 1 <= int(lengths[0]) <= 32
        ):
            self.page(HTTPStatus.BAD_REQUEST, "Invalid review submission")
            return
        body = self.rfile.read(int(lengths[0]))
        decision = self.decisions.get(body) if len(body) == int(lengths[0]) else None
        if decision is None or (match[2] and decision != self.actions[match[2]]):
            self.page(HTTPStatus.BAD_REQUEST, "Invalid review decision")
            return
        review = record_summary_decision(self.server.database, match[1], decision)
        if review is None or match[2] is None:
            self.show_review(review)
            return
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", self.path)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def show_review(
        self, review: SummaryReview | None, selected: ReviewDecision | None = None
    ) -> None:
        if review is None:
            self.page(HTTPStatus.NOT_FOUND, "This review link is invalid or has expired")
            return
        try:
            source_url = canonical_url(review.source_url)
        except ValueError:
            source = ""
        else:
            source = f'<p><a href="{escape(source_url)}">Read the original article</a></p>'

        if review.decision == "accepted":
            action = '<p class="decision">Interested. Detailed research was queued.</p>'
        elif review.decision == "declined":
            action = '<p class="decision">Not interested.</p>'
        elif selected is not None:
            action = (
                '<form id="review-decision" method="post" hidden>'
                f'<input type="hidden" name="decision" value="{selected}"></form>'
                '<noscript><p>Enable JavaScript and reopen this link to save your choice.</p></noscript>'
                f'<script>{SUBMIT_DECISION_SCRIPT}</script>'
            )
        else:
            action = """
            <form method="post">
              <button name="decision" value="accepted">Interested</button>
              <button name="decision" value="declined">Not interested</button>
            </form>
            """
        content = f"<p>{escape(review.summary)}</p>{source}{action}"
        self.page(HTTPStatus.OK, review.title, content)

    def page(self, status: HTTPStatus, title: str, content: str = "") -> None:
        title = escape(title)
        body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    body {{ margin: 0; color: #17212b; background: #f4f6f9; font: 1.1rem/1.6 system-ui, sans-serif; }}
    main {{ box-sizing: border-box; max-width: 42rem; margin: 8vh auto; padding: 1.5rem;
            background: white; overflow-wrap: anywhere; }}
    h1 {{ font-size: 1.7rem; line-height: 1.25; margin: 0; }}
    a {{ color: #23549b; }}
    form {{ display: flex; gap: .75rem; flex-wrap: wrap; margin-top: 1.5rem; }}
    button {{ padding: .5rem 1rem; border: 1px solid #23549b; border-radius: .25rem;
              background: white; color: #23549b; font: inherit; cursor: pointer; }}
    button[value=accepted] {{ background: #23549b; color: white; }}
    .decision {{ font-weight: 600; }}
  </style>
</head>
<body><main><h1>{title}</h1>{content}</main></body>
</html>""".encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            f"form-action 'self'; frame-ancestors 'none'; script-src 'sha256-{SUBMIT_DECISION_HASH}'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
