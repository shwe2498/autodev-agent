"""Board watcher — polls issue tracker for In-Progress tickets and auto-dispatches pipelines.

Daemon mode: `autodev watch` runs continuously, polling the issue tracker board
for tickets assigned to you that are "In Progress". When found, it auto-starts
the DEVELOP pipeline (bug or feature sub-workflow based on issue type).

Also provides approval polling — waits for human approval on comments
or wiki page status before advancing.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.table import Table

from autodev.config import AutoDevConfig, load_config
from autodev.clients.issue_tracker_client import IssueTrackerClient
from autodev.intent import Intent, Pipeline
from autodev.journal import SessionJournal

log = logging.getLogger("autodev.watcher")
console = Console()


@dataclass
class BoardTicket:
    """A ticket on the board."""
    key: str
    summary: str
    issue_type: str
    status: str
    priority: str


class BoardWatcher:
    """Watches the issue tracker board for tickets to auto-start."""

    def __init__(self, cfg: AutoDevConfig):
        self.cfg = cfg
        self.tracker = IssueTrackerClient(cfg.issue_tracker)
        self.journal = SessionJournal(cfg.workspace.journal_path)
        self._running = False
        self._processed: set[str] = set()

    def fetch_my_board(self, status_filter: str = "In Progress") -> list[BoardTicket]:
        """Fetch tickets assigned to me with a given status."""
        jql = f'assignee = currentUser() AND status = "{status_filter}" ORDER BY priority DESC, updated DESC'
        body = json.dumps({
            "jql": jql,
            "fields": ["summary", "issuetype", "status", "priority"],
            "maxResults": 20,
        })
        result = self.tracker.request("POST", "search/jql", body=body)
        if result.startswith("[error]"):
            log.error("Board query failed: %s", result)
            return []

        try:
            data = json.loads(result)
        except json.JSONDecodeError:
            return []

        tickets = []
        for issue in data.get("issues", []):
            f = issue.get("fields", {})
            tickets.append(BoardTicket(
                key=issue.get("key", "?"),
                summary=f.get("summary", "?"),
                issue_type=f.get("issuetype", {}).get("name", "?"),
                status=f.get("status", {}).get("name", "?"),
                priority=f.get("priority", {}).get("name", "?"),
            ))
        return tickets

    def display_board(self, tickets: list[BoardTicket]) -> None:
        """Display the board as a rich table."""
        table = Table(title="My Board — In Progress", show_lines=True)
        table.add_column("Key", style="bold cyan")
        table.add_column("Type", style="yellow")
        table.add_column("Priority")
        table.add_column("Summary")
        table.add_column("Status", style="green")

        for t in tickets:
            prio_style = {"Highest": "bold red", "High": "red", "Medium": "yellow"}.get(t.priority, "dim")
            table.add_row(t.key, t.issue_type, f"[{prio_style}]{t.priority}[/]", t.summary, t.status)

        console.print(table)

    def watch(
        self,
        poll_interval: int = 120,
        auto_start: bool = True,
        dry_run: bool = False,
    ) -> None:
        """Main watch loop — poll board and auto-dispatch."""
        self._running = True

        def _signal_handler(sig, frame):
            console.print("\n[yellow]Watch mode stopping...[/yellow]")
            self._running = False

        signal.signal(signal.SIGINT, _signal_handler)

        console.print("[bold cyan]AutoDev Watch Mode[/bold cyan]")
        console.print(f"[dim]Polling every {poll_interval}s for In-Progress tickets assigned to you.[/dim]")
        console.print("[dim]Press Ctrl+C to stop.[/dim]\n")

        self.journal.log("Watch mode started", phase="WATCH_START")

        while self._running:
            try:
                tickets = self.fetch_my_board("In Progress")

                if tickets:
                    self.display_board(tickets)

                    new_tickets = [t for t in tickets if t.key not in self._processed]

                    if new_tickets and auto_start:
                        for ticket in new_tickets:
                            if dry_run:
                                console.print(
                                    f"[dim][DRY RUN] Would start "
                                    f"{'BUG' if ticket.issue_type == 'Bug' else 'FEATURE'} "
                                    f"workflow for {ticket.key}: {ticket.summary}[/dim]"
                                )
                                self._processed.add(ticket.key)
                            else:
                                console.print(
                                    f"\n[bold green]> Auto-starting pipeline for "
                                    f"{ticket.key} ({ticket.issue_type})[/bold green]"
                                )
                                self.journal.log(
                                    f"Auto-dispatching {ticket.key} ({ticket.issue_type}): {ticket.summary}",
                                    phase="WATCH_DISPATCH",
                                )
                                self._dispatch_ticket(ticket)
                                self._processed.add(ticket.key)
                    elif not new_tickets:
                        console.print(f"[dim]All {len(tickets)} In-Progress tickets already being handled.[/dim]")
                else:
                    console.print("[dim]No In-Progress tickets found. Waiting...[/dim]")

            except Exception as exc:
                log.exception("Watch loop error: %s", exc)
                console.print(f"[red]Watch error: {exc}[/red]")

            if self._running:
                time.sleep(poll_interval)

        self.journal.log("Watch mode stopped", phase="WATCH_STOP")
        console.print("[bold cyan]Watch mode stopped.[/bold cyan]")

    def _dispatch_ticket(self, ticket: BoardTicket) -> None:
        """Dispatch a ticket to the appropriate pipeline."""
        from autodev.orchestrator import AutoDevOrchestrator

        orch = AutoDevOrchestrator(cfg=self.cfg)

        intent = Intent(
            pipeline=Pipeline.DEVELOP,
            ticket=ticket.key,
            unattended=True,
            raw_input=f"develop {ticket.key}",
        )

        try:
            orch.execute(intent)
        except Exception as exc:
            log.exception("Pipeline failed for %s: %s", ticket.key, exc)
            console.print(f"[red]Pipeline failed for {ticket.key}: {exc}[/red]")
            self.journal.log(
                f"Pipeline FAILED for {ticket.key}: {exc}",
                pipeline="DEVELOP",
                phase="ERROR",
            )


class ApprovalPoller:
    """Polls issue tracker comments for human approval signals."""

    APPROVAL_KEYWORDS = [
        "approved", "lgtm", "go ahead", "ok to implement",
        "looks good", "proceed", "ship it", "accepted",
    ]

    REJECTION_KEYWORDS = [
        "rejected", "needs changes", "rework", "not approved",
        "nack", "please revise",
    ]

    def __init__(self, tracker: IssueTrackerClient, journal: SessionJournal):
        self.tracker = tracker
        self.journal = journal

    def wait_for_approval(
        self,
        ticket_key: str,
        timeout: int = 7200,
        poll_interval: int = 60,
        since_comment_count: int = 0,
        interactive: bool = False,
    ) -> dict[str, Any]:
        """Wait for approval — interactively or by polling."""
        if interactive:
            return self._interactive_approval(ticket_key)

        deadline = time.time() + timeout
        log.info("Waiting for approval on %s (timeout=%ds)", ticket_key, timeout)
        console.print(f"[dim]Waiting for approval on {ticket_key}...[/dim]")

        while time.time() < deadline:
            result = self.tracker.request("GET", f"issue/{ticket_key}", query_params="fields=comment")
            if result.startswith("[error]"):
                log.error("Failed to check comments: %s", result)
                time.sleep(poll_interval)
                continue

            try:
                data = json.loads(result)
            except json.JSONDecodeError:
                time.sleep(poll_interval)
                continue

            comments = data.get("fields", {}).get("comment", {}).get("comments", [])
            new_comments = comments[since_comment_count:]
            for c in new_comments:
                body_text = self._extract_comment_text(c)
                author = c.get("author", {}).get("displayName", "Unknown")

                if self._is_approval(body_text):
                    msg = f"Approved by {author}: {body_text[:200]}"
                    console.print(f"[green]{msg}[/green]")
                    self.journal.log(msg, phase="APPROVAL")
                    return {"approved": True, "comment": body_text, "author": author, "timed_out": False}

                if self._is_rejection(body_text):
                    msg = f"Rejected by {author}: {body_text[:200]}"
                    console.print(f"[red]{msg}[/red]")
                    self.journal.log(msg, phase="APPROVAL")
                    return {"approved": False, "comment": body_text, "author": author, "timed_out": False}

            time.sleep(poll_interval)

        return {"approved": False, "comment": "", "author": "", "timed_out": True}

    def _interactive_approval(self, ticket_key: str) -> dict[str, Any]:
        """Prompt the user interactively for approval."""
        console.print()
        console.print(f"[bold yellow]=== Approval needed for {ticket_key} ===[/bold yellow]")
        console.print("[dim]The design has been published. Review it, then choose:[/dim]")
        console.print("  [green]y/yes/approve[/green]  — approve and proceed")
        console.print("  [red]n/no/reject[/red]    — reject (feedback requested)")
        console.print("  [yellow]s/skip[/yellow]         — skip and proceed anyway")
        console.print()

        while True:
            try:
                answer = console.input("[bold cyan]Approve? (y/n/s): [/bold cyan]").strip().lower()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[yellow]Interrupted — treating as skip.[/yellow]")
                self.journal.log(f"Approval for {ticket_key}: interrupted, skipping", phase="APPROVAL")
                return {"approved": True, "comment": "User interrupted — proceeding", "author": "interactive", "timed_out": False}

            if answer in ("y", "yes", "approve", "approved", "lgtm"):
                self.journal.log(f"Design approved interactively for {ticket_key}", phase="APPROVAL")
                return {"approved": True, "comment": "Approved interactively", "author": "interactive", "timed_out": False}

            if answer in ("n", "no", "reject", "rejected", "nack"):
                feedback = console.input("[dim]Feedback (optional): [/dim]").strip()
                msg = f"Rejected interactively: {feedback}" if feedback else "Rejected interactively"
                self.journal.log(f"Design rejected for {ticket_key}: {feedback or '(no reason)'}", phase="APPROVAL")
                return {"approved": False, "comment": msg, "author": "interactive", "timed_out": False}

            if answer in ("s", "skip"):
                self.journal.log(f"Approval skipped for {ticket_key}", phase="APPROVAL")
                return {"approved": True, "comment": "Approval skipped", "author": "interactive", "timed_out": False}

            console.print("[dim]Please enter y, n, or s.[/dim]")

    def _extract_comment_text(self, comment: dict) -> str:
        """Extract plain text from a comment (ADF format)."""
        body = comment.get("body", {})
        if isinstance(body, str):
            return body
        return self._adf_to_text(body)

    def _adf_to_text(self, node: Any) -> str:
        if isinstance(node, str):
            return node
        if isinstance(node, dict):
            t = node.get("text", "")
            content = node.get("content", [])
            return t + "".join(self._adf_to_text(c) for c in content)
        if isinstance(node, list):
            return "".join(self._adf_to_text(c) for c in node)
        return ""

    def _is_approval(self, text: str) -> bool:
        lower = text.lower()
        return any(kw in lower for kw in self.APPROVAL_KEYWORDS)

    def _is_rejection(self, text: str) -> bool:
        lower = text.lower()
        return any(kw in lower for kw in self.REJECTION_KEYWORDS)
