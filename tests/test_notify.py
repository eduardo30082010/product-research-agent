"""The Telegram report hand-off: one request to the n8n webhook when `pra run` ends."""

import os
import time

import httpx
import pytest

from pra import notify

URL = "http://localhost:5678/webhook/pra-run"
SECRET = "s3cr3t-value"

REPORT_MD = """# Product research report: 2026-12-05

Every number is computed by code from the linked sources and dated. Missing values show as "unknown".

## United States (USD)

### Proven and rising

#### 1. Posture Corrector

Health · Score 71 of 100 · Confidence: high

#### 2. Exercise Rings

Sports · Score 64 of 100 · Confidence: medium

### Emerging (higher risk)

> Only 0 products met the evidence bar this week.

## Brazil (BRL)

### Proven and rising

> Only 0 products met the evidence bar this week.

### Emerging (higher risk)

> Only 0 products met the evidence bar this week.

## Past picks

No past picks are due for a check this week.

## Run summary

- Candidates collected: 74

### Selection funnel

- Candidates: 74
- Researched: 5
- Picked: 2

### Researched products

| Product | Country |
|---|---|
"""


def _report(root, day, html=b"<html>report</html>", md=REPORT_MD, age=0.0):
    folder = root / day
    folder.mkdir(parents=True)
    (folder / "report.html").write_bytes(html)
    (folder / "report.md").write_text(md, encoding="utf-8")
    stamp = time.time() - age
    os.utime(folder / "report.html", (stamp, stamp))
    return folder


def _recorder():
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        return httpx.Response(200)

    return seen, httpx.MockTransport(handle)


def _fields(request: httpx.Request) -> str:
    return request.content.decode("utf-8", "replace")


def test_done_sends_summary_and_report(tmp_path, capsys):
    _report(tmp_path, "2026-12-05")
    seen, transport = _recorder()
    notify.notify(0, "pra run: done. Report: x", tmp_path, url=URL, secret=SECRET, transport=transport)
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST" and str(req.url) == URL
    assert req.headers["X-PRA-Secret"] == SECRET
    body = _fields(req)
    assert 'name="exit_code"\r\n\r\n0\r\n' in body
    assert 'name="summary"' in body and "Posture Corrector" in body
    assert 'name="report"; filename="report.html"' in body and "<html>report</html>" in body
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("code", [78, 1])
def test_needs_you_sends_the_result_line(tmp_path, code):
    _report(tmp_path, "2026-12-05")
    seen, transport = _recorder()
    line = f"pra run: CJ_API_KEY is not set (exit code {code})."
    notify.notify(code, line, tmp_path, url=URL, secret=SECRET, transport=transport)
    assert len(seen) == 1
    body = _fields(seen[0])
    assert f'name="exit_code"\r\n\r\n{code}\r\n' in body and line in body
    assert 'name="report"' not in body


def test_paused_sends_nothing(tmp_path, capsys):
    seen, transport = _recorder()
    notify.notify(75, "paused", tmp_path, url=URL, secret=SECRET, transport=transport)
    assert seen == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize(("url", "secret"), [(None, SECRET), (URL, None), ("", SECRET), (URL, "  ")])
def test_unset_sends_nothing(tmp_path, capsys, url, secret):
    seen, transport = _recorder()
    notify.notify(0, "done", tmp_path, url=url, secret=secret, transport=transport)
    assert seen == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_refused_or_timeout_prints_one_line(tmp_path, capsys, error):
    _report(tmp_path, "2026-12-05")

    def handle(request):
        raise error

    notify.notify(0, "done", tmp_path, url=URL + "?k=" + SECRET, secret=SECRET,
                  transport=httpx.MockTransport(handle))
    out = capsys.readouterr()
    lines = (out.out + out.err).splitlines()
    assert len(lines) == 1 and "not sent" in lines[0]
    assert SECRET not in lines[0]


def test_an_error_answer_prints_one_line(tmp_path, capsys):
    _report(tmp_path, "2026-12-05")
    notify.notify(0, "done", tmp_path, url=URL, secret=SECRET,
                  transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    out = capsys.readouterr()
    lines = (out.out + out.err).splitlines()
    assert len(lines) == 1 and "not sent" in lines[0] and "403" in lines[0]


def test_newest_report_is_attached(tmp_path):
    _report(tmp_path, "2026-12-09", html=b"<html>new</html>")
    _report(tmp_path, "2026-12-07", html=b"<html>old</html>", age=3600)
    seen, transport = _recorder()
    notify.notify(0, "done", tmp_path, url=URL, secret=SECRET, transport=transport)
    body = _fields(seen[0])
    assert "<html>new</html>" in body and "<html>old</html>" not in body


def test_done_without_a_report_still_sends_the_result(tmp_path):
    seen, transport = _recorder()
    notify.notify(0, "done", tmp_path / "missing", url=URL, secret=SECRET, transport=transport)
    assert len(seen) == 1 and 'name="report"' not in _fields(seen[0])


def test_summary_counts_picks():
    text = notify.summary(REPORT_MD)
    assert "2026-12-05" in text
    assert "United States" in text and "Brazil" in text
    assert "Proven and rising: 2 (Posture Corrector, Exercise Rings)" in text
    assert "Emerging (higher risk): 0" in text
    assert "Candidates: 74" in text and "Picked: 2" in text
    assert "Researched products" not in text and "Candidates collected" not in text
    assert "Past picks" not in text


def test_summary_stays_under_the_telegram_limit():
    many = "".join(f"#### {i}. {'Long product name ' * 20}{i}\n\n" for i in range(1, 60))
    md = REPORT_MD.replace("#### 1. Posture Corrector", many)
    assert len(notify.summary(md)) <= notify.MAX_TEXT


def test_summary_keeps_pick_id():
    text = notify.summary(REPORT_MD.replace("#### 1. Posture Corrector", "#### 1. Posture Corrector (pick 42)"))
    assert "Proven and rising: 2 (Posture Corrector (pick 42), Exercise Rings)" in text


def test_notify_sends_given_html(tmp_path):
    _report(tmp_path, "2026-12-05")
    deep = tmp_path / "deep"
    deep.mkdir()
    (deep / "x.html").write_bytes(b"<html>deep</html>")
    (deep / "x.md").write_text("# Deep research: Foam Roller (pick 7)\n", encoding="utf-8")
    seen, transport = _recorder()
    notify.notify(0, "deep", tmp_path, url=URL, secret=SECRET, transport=transport, html=deep / "x.html",
                  summarize=lambda md: "SUMMARY " + md.splitlines()[0])
    body = _fields(seen[0])
    assert "<html>deep</html>" in body and "<html>report</html>" not in body
    assert "SUMMARY # Deep research: Foam Roller (pick 7)" in body
