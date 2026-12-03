"""Alerts. Every channel is optional and configured by environment variables:

  GitHub issues (used when running on GitHub Actions)
    ALERT_GITHUB_ISSUES=1, GITHUB_TOKEN, GITHUB_REPOSITORY, ALERT_MENTION=<your login>
    Stock alert -> issue that @mentions you (GitHub app push + email). Re-alerts become comments.
    When the stock is gone the issue is closed, so open issues = what's buyable right now.
  ntfy phone push:    NTFY_TOPIC (+ NTFY_SERVER, default https://ntfy.sh)
  Telegram:           TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request


def _req(url: str, data: dict | bytes | None = None, headers: dict | None = None, method: str | None = None):
    body = json.dumps(data).encode() if isinstance(data, dict) else data
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method or ("POST" if body else "GET"))
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    return json.loads(raw) if raw and raw[:1] in b"[{" else None


def _gh():
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (token and repo and os.environ.get("ALERT_GITHUB_ISSUES")):
        return None
    return f"https://api.github.com/repos/{repo}", {
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "Content-Type": "application/json", "User-Agent": "ps5-watch"}


def _open_issues(api: str, hdr: dict) -> list[dict]:
    return [i for i in (_req(f"{api}/issues?state=open&per_page=100", headers=hdr) or []) if "pull_request" not in i]


def send(title: str, body: str, click_url: str | None = None, urgent: bool = False) -> list[str]:
    sent: list[str] = []

    gh = _gh()
    if gh:
        api, hdr = gh
        mention = os.environ.get("ALERT_MENTION")
        text = body + (f"\n\n**Buy:** {click_url}" if click_url else "") + (f"\n\n@{mention}" if mention and urgent else "")
        try:
            same = next((i for i in _open_issues(api, hdr) if i["title"] == title), None)
            if same:
                _req(f"{api}/issues/{same['number']}/comments", {"body": text}, hdr)
            else:
                _req(f"{api}/issues", {"title": title, "body": text}, hdr)
            sent.append("github")
        except Exception as e:
            print(f"  ! github issue failed: {e}")

    topic = os.environ.get("NTFY_TOPIC")
    if topic:
        server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
        headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore"),
                   "Priority": "5" if urgent else "3", "Tags": "video_game" if urgent else "warning"}
        if click_url:
            headers["Click"] = click_url
            headers["Actions"] = f"view, Open product, {click_url}"
        try:
            _req(f"{server}/{urllib.parse.quote(topic)}", body.encode("utf-8"), headers)
            sent.append("ntfy")
        except Exception as e:
            print(f"  ! ntfy failed: {e}")

    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            _req(f"https://api.telegram.org/bot{token}/sendMessage",
                 {"chat_id": chat, "text": f"{title}\n{body}" + (f"\n{click_url}" if click_url else "")},
                 {"Content-Type": "application/json"})
            sent.append("telegram")
        except Exception as e:
            print(f"  ! telegram failed: {e}")

    if not sent:
        print(f"  [no notifier configured] {title} | {body} | {click_url or ''}")
    return sent


def resolve(title_suffix: str, note: str) -> None:
    """Close open GitHub alert issues for a page once it is no longer buyable."""
    gh = _gh()
    if not gh:
        return
    api, hdr = gh
    try:
        for i in _open_issues(api, hdr):
            if i["title"].startswith("PS5 ") and i["title"].endswith(title_suffix):
                _req(f"{api}/issues/{i['number']}/comments", {"body": note}, hdr)
                _req(f"{api}/issues/{i['number']}", {"state": "closed"}, hdr, method="PATCH")
    except Exception as e:
        print(f"  ! github close failed: {e}")
