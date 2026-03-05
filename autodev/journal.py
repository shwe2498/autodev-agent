"""Session journal — persistent audit trail for all AutoDev actions."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

log = logging.getLogger("autodev.journal")


class SessionJournal:
    """Append-only markdown journal for the current session."""

    def __init__(self, journal_dir: Path):
        self.journal_dir = journal_dir
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self.date_str = datetime.now().strftime("%Y-%m-%d")
        self.path = self.journal_dir / f"session-{self.date_str}.md"
        self._current_pipeline: str | None = None
        self._entries: list[str] = []

        if not self.path.exists():
            self._write_header()
        else:
            log.info("Resuming session journal: %s", self.path)

    def _write_header(self) -> None:
        with open(self.path, "w") as f:
            f.write(f"# AutoDev Session — {self.date_str}\n\n")
        log.info("Created session journal: %s", self.path)

    def start_pipeline(self, name: str, context: str = "") -> None:
        """Mark the start of a pipeline."""
        self._current_pipeline = name
        entry = f"\n## Pipeline: {name}"
        if context:
            entry += f" ({context})"
        entry += "\n"
        self._append(entry)

    def log(
        self,
        entry: str,
        pipeline: str | None = None,
        phase: str | None = None,
    ) -> str:
        """Append a timestamped entry to the journal.

        Returns the formatted entry (for use as a tool result).
        """
        now = datetime.now().strftime("%H:%M")
        p = pipeline or self._current_pipeline or "?"
        parts = [f"- [{now}]"]
        if phase:
            parts.append(f"Phase: {phase} —")
        parts.append(entry)
        line = " ".join(parts) + "\n"
        self._append(line)
        self._entries.append(line)
        return f"[journaled] {line.strip()}"

    def write_morning_summary(
        self,
        status: str,
        ticket: str = "",
        branch: str = "",
        pr_url: str = "",
        auto_decisions: int = 0,
        corrections: list[str] | None = None,
        action_needed: str = "",
    ) -> None:
        """Write the unattended-mode morning summary."""
        lines = [
            "\n## Morning Summary\n",
            f"**Status:** {status}",
        ]
        if ticket:
            lines.append(f"**Ticket:** {ticket}")
        if branch:
            lines.append(f"**Branch:** {branch}")
        if pr_url:
            lines.append(f"**PR:** {pr_url}")
        if auto_decisions:
            lines.append(f"**Auto-decisions made:** {auto_decisions}")
        if corrections:
            lines.append(f"**Self-corrections:** {', '.join(corrections)}")
        if action_needed:
            lines.append(f"**Action needed from you:** {action_needed}")
        lines.append("")
        self._append("\n".join(lines) + "\n")

    def get_last_phase(self, pipeline: str) -> str | None:
        """Read the journal to find the last completed phase for a pipeline.

        Used for resume-after-interruption.
        """
        try:
            content = self.path.read_text()
        except OSError:
            return None

        last_phase = None
        in_pipeline = False
        for line in content.splitlines():
            if f"## Pipeline: {pipeline}" in line:
                in_pipeline = True
                continue
            if line.startswith("## Pipeline:") and in_pipeline:
                break
            if in_pipeline and "Phase:" in line:
                idx = line.index("Phase:")
                rest = line[idx + 6:].strip()
                phase = rest.split("—")[0].strip().split(" ")[0].strip()
                if "✅" in line or "✓" in line or "COMPLETE" in line.upper():
                    last_phase = phase

        return last_phase

    def read_full(self) -> str:
        """Read the full journal content."""
        try:
            return self.path.read_text()
        except OSError:
            return "(no journal found)"

    def _append(self, text: str) -> None:
        with open(self.path, "a") as f:
            f.write(text)
