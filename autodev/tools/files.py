"""File tools — read, write, edit, and search files in the workspace."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

log = logging.getLogger("autodev.tools.files")


def _resolve(path: str, default_cwd: str = ".") -> Path:
    """Resolve a path, treating relative paths as relative to project dir."""
    p = Path(path)
    if not p.is_absolute():
        p = Path(default_cwd) / p
    return p


def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
    """Read file contents, optionally a line range (1-based)."""
    p = _resolve(path)
    if not p.exists():
        return f"[error] File not found: {p}"
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        total = len(lines)
        s = max(1, start_line) - 1
        e = total if end_line is None else min(end_line, total)
        selected = lines[s:e]
        header = f"[{p} — lines {s + 1}-{e} of {total}]\n"
        return header + "".join(selected)
    except OSError as exc:
        return f"[error] Cannot read {p}: {exc}"


def write_file(path: str, content: str) -> str:
    """Create or overwrite a file."""
    p = _resolve(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"[ok] Wrote {len(content)} chars to {p}"
    except OSError as exc:
        return f"[error] Cannot write {p}: {exc}"


def edit_file(path: str, old_string: str, new_string: str) -> str:
    """Replace exactly one occurrence of old_string with new_string in a file."""
    p = _resolve(path)
    if not p.exists():
        return f"[error] File not found: {p}"
    try:
        text = p.read_text(encoding="utf-8")
        count = text.count(old_string)
        if count == 0:
            return f"[error] old_string not found in {p}"
        if count > 1:
            return f"[error] old_string matches {count} locations in {p} — be more specific"
        new_text = text.replace(old_string, new_string, 1)
        p.write_text(new_text, encoding="utf-8")
        return f"[ok] Replaced 1 occurrence in {p}"
    except OSError as exc:
        return f"[error] Cannot edit {p}: {exc}"


def search_code(
    pattern: str,
    path: str | None = None,
    file_glob: str | None = None,
    include: str | None = None,
    max_results: int = 50,
    default_cwd: str = ".",
) -> str:
    """Grep the codebase for a regex pattern."""
    cmd = ["grep", "-rnI", "--color=never"]
    glob = file_glob or include
    if glob:
        cmd.extend(["--include", glob])
    cmd.append(pattern)
    cmd.append(path or ".")

    try:
        result = subprocess.run(
            cmd,
            cwd=default_cwd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        lines = result.stdout.splitlines()
        if len(lines) > max_results:
            lines = lines[:max_results]
            lines.append(f"... [{len(result.stdout.splitlines()) - max_results} more matches]")
        return "\n".join(lines) if lines else "[no matches]"
    except subprocess.TimeoutExpired:
        return "[error] Search timed out"
    except OSError as exc:
        return f"[error] Search failed: {exc}"
