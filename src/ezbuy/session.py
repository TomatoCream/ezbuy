"""Persisting the ezbuy login cookies between CLI runs.

The session lives in ``$XDG_CONFIG_HOME/ezbuy/session.json`` (mode 0600).
``EZBUY_COOKIE`` (a raw ``Cookie:`` header value) overrides the file.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

API_HOST_SUFFIX = "ezbuy.sg"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "ezbuy"


def session_path() -> Path:
    return config_dir() / "session.json"


def parse_cookie_header(header: str) -> dict[str, str]:
    """Parse ``"a=1; b=2"`` (optionally prefixed with ``Cookie:``) into a dict."""
    header = header.strip()
    if header.lower().startswith("cookie:"):
        header = header[len("cookie:") :]
    cookies: dict[str, str] = {}
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            cookies[name.strip()] = value.strip()
    return cookies


def _curl_tokens(command: str) -> list[str]:
    # join bash line continuations; Chrome uses $'…' quoting when a value has escapes
    command = re.sub(r"\\\r?\n", " ", command)
    command = re.sub(r"(^|\s)\$'", r"\1'", command)
    try:
        return shlex.split(command)  # already unquoted
    except ValueError:
        tokens = re.findall(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"|\S+", command)
        # strip only a matching pair of outer quotes; values may contain quotes
        return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"" else t for t in tokens]


def cookies_from_curl(command: str) -> tuple[str, dict[str, str]]:
    """Parse a browser "Copy as cURL (bash)" command → ``(url, cookies)``.

    Picks up both ``-H 'cookie: …'`` and ``-b '…'`` / ``--cookie '…'``.
    """
    tokens = _curl_tokens(command)
    url = next((t for t in tokens if t.startswith(("http://", "https://"))), "")
    cookies: dict[str, str] = {}
    for flag, value in zip(tokens, tokens[1:]):
        if flag in ("-H", "--header") and value.lower().startswith("cookie:"):
            cookies.update(parse_cookie_header(value))
        elif flag in ("-b", "--cookie") and "=" in value:
            cookies.update(parse_cookie_header(value))
    for token in tokens:  # --header=… / --cookie=… forms
        if token.startswith("--header=") and token[9:].lower().startswith("cookie:"):
            cookies.update(parse_cookie_header(token[9:]))
        elif token.startswith("--cookie=") and "=" in token[9:]:
            cookies.update(parse_cookie_header(token[9:]))
    return url, cookies


def extract_cookies(text: str, *, strict: bool = False) -> dict[str, str]:
    """Cookies from a pasted cURL command or a raw ``Cookie`` header value.

    ``strict`` (used for clipboard contents) only accepts a cURL command aimed at
    ezbuy or text explicitly prefixed ``cookie:`` — so random clipboard text
    containing ``=`` isn't mistaken for a session.
    """
    text = text.strip()
    if text.startswith("curl"):
        url, cookies = cookies_from_curl(text)
        host = url.split("/")[2] if "//" in url else ""
        if url and not host.endswith(API_HOST_SUFFIX):
            return {}
        return cookies
    if strict and not text.lower().startswith("cookie:"):
        return {}
    return parse_cookie_header(text)


def cookies_from_har(path: Path) -> dict[str, str]:
    """Pull the most recent ezbuy API ``Cookie`` header out of a HAR file.

    Chrome's default "Export HAR (sanitized)" strips cookies; export with
    sensitive data included for this to find anything.
    """
    har = json.loads(path.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for entry in har.get("log", {}).get("entries", []):
        request = entry.get("request", {})
        host = request.get("url", "").split("/")[2] if "//" in request.get("url", "") else ""
        if not host.endswith(API_HOST_SUFFIX):
            continue
        for header in request.get("headers", []):
            if header.get("name", "").lower() == "cookie":
                found = parse_cookie_header(header.get("value", "")) or found
        for cookie in request.get("cookies", []):
            if cookie.get("name"):
                found[cookie["name"]] = cookie.get("value", "")
    return found


@dataclass
class Session:
    cookies: dict[str, str] = field(default_factory=dict)
    account: str = ""
    saved_at: float = 0.0

    @property
    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    @classmethod
    def load(cls, path: Path | None = None) -> Session:
        env = os.environ.get("EZBUY_COOKIE")
        if env:
            return cls(cookies=parse_cookie_header(env), account="(EZBUY_COOKIE)")
        path = path or session_path()
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            cookies=dict(data.get("cookies", {})),
            account=data.get("account", ""),
            saved_at=float(data.get("saved_at", 0)),
        )

    def save(self, path: Path | None = None) -> Path:
        path = path or session_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.saved_at = time.time()
        payload = json.dumps(
            {"cookies": self.cookies, "account": self.account, "saved_at": self.saved_at},
            indent=2,
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(path, 0o600)
        return path

    @staticmethod
    def clear(path: Path | None = None) -> bool:
        path = path or session_path()
        if path.exists():
            path.unlink()
            return True
        return False
