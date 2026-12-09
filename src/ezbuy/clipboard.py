"""Read the system clipboard via whichever CLI tool is installed."""

from __future__ import annotations

import os
import shutil
import subprocess


def _commands() -> list[list[str]]:
    cmds: list[list[str]] = []
    if os.environ.get("WAYLAND_DISPLAY"):
        cmds.append(["wl-paste", "--no-newline"])
    if os.environ.get("DISPLAY"):
        cmds += [["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]]
    cmds.append(["pbpaste"])
    return cmds


def read_clipboard() -> str | None:
    """Clipboard text, or ``None`` if no tool works or the clipboard is empty."""
    for cmd in _commands():
        if not shutil.which(cmd[0]):
            continue
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=3, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        text = out.decode("utf-8", errors="replace").strip()
        if text:
            return text
    return None
