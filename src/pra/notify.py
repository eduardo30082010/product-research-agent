"""The Telegram report: when `pra run` (or `pra deep`) ends, one request to an n8n webhook on this PC.

n8n sends the Telegram message (docs/superpowers/specs/2026-12-05-telegram-report-design.md).
This uses no Claude call. A failure here never touches the run: it prints one line and returns.
Exit codes that notify: 0 (done: summary and report.html), 78 and 1 (need the owner: the result
line). 75 (paused, retried by itself) sends nothing, and so does a run without both .env values.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import httpx

NOTIFY_CODES = (0, 78, 1)
TIMEOUT = 10.0  # seconds; n8n runs on this PC
MAX_TEXT = 3500  # Telegram allows 4096 characters; n8n adds a heading
FUNNEL = "### Selection funnel"


def summary(md_text: str) -> str:
    """Date, picks per country and list (with names), and the selection funnel, from report.md."""
    out: list[str] = []
    lists: list[tuple[str, list[str]]] = []  # (list title, pick names) of the current country
    section = None  # "country", "funnel" or None

    def flush() -> None:
        for title, picks in lists:
            names = f" ({', '.join(picks)})" if picks else ""
            out.append(f"  {title}: {len(picks)}{names}")
        lists.clear()

    for line in md_text.splitlines():
        if line.startswith("# "):
            out.append(line[2:].strip())
        elif line.startswith("## "):
            flush()
            title = line[3:].strip()
            # A country heading names its currency: "United States (USD)"; "Past picks" does not.
            section = "country" if re.search(r"\([A-Z]{3}\)$", title) else None
            if section:
                out.append(title)
        elif line.startswith("### "):
            if section == "country":
                lists.append((line[4:].strip(), []))
            elif line.strip() == FUNNEL:
                out.append("Selection funnel:")
                section = "funnel"
            else:
                section = None
        elif line.startswith("#### ") and section == "country" and lists:
            lists[-1][1].append(re.sub(r"^\d+\.\s*", "", line[5:].strip()))
        elif section == "funnel" and line.startswith("- "):
            out.append("  " + line[2:].strip())
    flush()
    text = "\n".join(out)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _newest_report(reports_dir: Path) -> Path | None:
    found = list(reports_dir.glob("*/report.html")) if reports_dir.is_dir() else []
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def notify(code: int, result: str, reports_dir: Path, *, url: str | None, secret: str | None,
           transport: httpx.BaseTransport | None = None, html: Path | None = None,
           summarize=summary) -> None:
    """Send this run's result to the n8n webhook; never raises.

    `html` sends that report (pra deep) instead of the newest daily one; `summarize` reads its .md.
    """
    url, secret = (url or "").strip(), (secret or "").strip()
    if code not in NOTIFY_CODES or not url or not secret:
        return
    try:
        data = {"exit_code": str(code), "result": result, "summary": ""}
        files = {}
        # The report this run just wrote is the newest one, also for a run resumed on a later day.
        if code == 0 and html is None:
            html = _newest_report(Path(reports_dir))
        if code == 0 and html is not None:
            md = html.with_suffix(".md")
            data["summary"] = summarize(md.read_text(encoding="utf-8")) if md.is_file() else ""
            files["report"] = ("report.html", html.read_bytes(), "text/html")
        # Every field as a form part, so the request is multipart with or without the file.
        parts = {name: (None, value) for name, value in data.items()} | files
        with httpx.Client(timeout=TIMEOUT, transport=transport) as client:
            answer = client.post(url, files=parts, headers={"X-PRA-Secret": secret})
        if answer.status_code >= 400:
            print(f"pra run: Telegram report not sent (n8n answered HTTP {answer.status_code}).")
    except Exception as e:  # n8n off, Docker stopped, a timeout: the run's result stands
        # Only the error's type: its text can hold the webhook address.
        print(f"pra run: Telegram report not sent ({type(e).__name__}).", file=sys.stdout)
