"""AutoDev CLI — subcommands + interactive REPL.

Usage:
  autodev develop PROJ-5000                # Run DEVELOP pipeline
  autodev develop PROJ-5000 --unattended   # Unattended (overnight)
  autodev review                           # Review all pending PRs
  autodev review 18700                     # Review specific PR
  autodev ship                             # Commit, push, PR
  autodev scan                             # Quality gate
  autodev status                           # Morning brief
  autodev next                             # What should I do?
  autodev chat                             # Interactive REPL
  autodev run "full cycle on 5000"         # Natural language
"""

from __future__ import annotations

import argparse
import logging
import sys

from rich.console import Console

console = Console()


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stderr)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _print_banner() -> None:
    console.print(
        r"""[bold cyan]
    ___         __        ____           
   /   | __  __/ /_____  / __ \___ _   __
  / /| |/ / / / __/ __ \/ / / / _ \ | / /
 / ___ / /_/ / /_/ /_/ / /_/ /  __/ |/ / 
/_/  |_\__,_/\__/\____/_____/\___/|___/  
[/bold cyan][dim]Autonomous Developer Agent v1.0[/dim]
"""
    )


def cmd_develop(args: argparse.Namespace) -> None:
    """Execute DEVELOP pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    ticket = args.ticket

    intent = Intent(
        pipeline=Pipeline.DEVELOP,
        ticket=ticket,
        unattended=args.unattended,
        raw_input=f"develop {ticket}",
    )
    orch.execute(intent)


def cmd_revise(args: argparse.Namespace) -> None:
    """Execute REVISE pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    ticket = args.ticket
    feedback = " ".join(args.feedback) if args.feedback else ""

    intent = Intent(
        pipeline=Pipeline.REVISE,
        ticket=ticket,
        feedback=feedback,
        raw_input=f"revise {ticket}: {feedback}" if feedback else f"revise {ticket}",
    )
    orch.execute(intent)


def cmd_review(args: argparse.Namespace) -> None:
    """Execute REVIEW pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    if args.pr_id:
        intent = Intent(
            pipeline=Pipeline.REVIEW_SINGLE,
            pr_id=int(args.pr_id),
            raw_input=f"review PR #{args.pr_id}",
        )
    else:
        intent = Intent(pipeline=Pipeline.REVIEW, raw_input="review PRs")

    orch.execute(intent)


def cmd_ship(args: argparse.Namespace) -> None:
    """Execute SHIP pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()
    intent = Intent(
        pipeline=Pipeline.SHIP,
        unattended=args.unattended,
        raw_input="ship it",
    )
    orch.execute(intent)


def cmd_scan(args: argparse.Namespace) -> None:
    """Execute QUALITY_GATE pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()
    intent = Intent(pipeline=Pipeline.QUALITY_GATE, raw_input="scan")
    orch.execute(intent)


def cmd_status(args: argparse.Namespace) -> None:
    """Execute BRIEF pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()
    intent = Intent(pipeline=Pipeline.BRIEF, raw_input="status")
    orch.execute(intent)


def cmd_next(args: argparse.Namespace) -> None:
    """Execute NEXT pipeline."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()
    intent = Intent(pipeline=Pipeline.NEXT, raw_input="next")
    orch.execute(intent)


def cmd_run(args: argparse.Namespace) -> None:
    """Execute from natural language."""
    from autodev.orchestrator import AutoDevOrchestrator

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()
    text = " ".join(args.text)
    orch.execute_from_text(text)


def cmd_smart_ci(args: argparse.Namespace) -> None:
    """Execute SMART_CI pipeline — intelligent test selection."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    raw_parts = ["smart-ci"]
    ticket = None

    if args.commit:
        raw_parts.append(f"commit {args.commit}")
    if args.ticket:
        ticket = args.ticket
        raw_parts.append(ticket)

    intent = Intent(
        pipeline=Pipeline.SMART_CI,
        ticket=ticket,
        raw_input=" ".join(raw_parts),
    )
    intent._commit_sha = args.commit  # type: ignore[attr-defined]
    orch.execute(intent)


def cmd_create_test(args: argparse.Namespace) -> None:
    """Execute CREATE_TEST pipeline — test suite authoring assistant."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    description = " ".join(args.description) if args.description else ""

    intent = Intent(
        pipeline=Pipeline.CREATE_TEST,
        raw_input=f"create test {description}".strip(),
    )
    orch.execute(intent)


def cmd_chat(args: argparse.Namespace) -> None:
    """Interactive REPL — like Copilot chat, but in the terminal."""
    from autodev.orchestrator import AutoDevOrchestrator

    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        has_prompt_toolkit = True
    except ImportError:
        has_prompt_toolkit = False

    orch = AutoDevOrchestrator(config_path=args.config)
    orch.bootstrap()

    console.print("\n[bold]AutoDev Interactive Mode[/bold]")
    console.print("[dim]Type natural language commands. 'quit' to exit.[/dim]")
    console.print("[dim]Examples: 'work on PROJ-5000', 'review PRs', 'ship it', 'status'[/dim]\n")

    if has_prompt_toolkit:
        from pathlib import Path
        history_file = Path.home() / ".autodev_history"
        session = PromptSession(
            history=FileHistory(str(history_file)),
            auto_suggest=AutoSuggestFromHistory(),
        )
        get_input = lambda: session.prompt("autodev> ")
    else:
        get_input = lambda: input("autodev> ")

    while True:
        try:
            user_input = get_input().strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Bye![/dim]")
            break

        if not user_input:
            continue
        if user_input.lower() in ("quit", "exit", "q"):
            console.print("[dim]Bye![/dim]")
            break

        try:
            orch.execute_from_text(user_input)
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted. Pipeline aborted.[/yellow]")
        except Exception as exc:
            console.print(f"[red]Error: {exc}[/red]")
            logging.getLogger("autodev").exception("Unhandled error")


def cmd_journal(args: argparse.Namespace) -> None:
    """Show the current session journal."""
    from autodev.config import load_config
    from autodev.journal import SessionJournal

    cfg = load_config(args.config)
    journal = SessionJournal(cfg.workspace.journal_path)
    console.print(journal.read_full())


def cmd_watch(args: argparse.Namespace) -> None:
    """Watch the issue tracker board and auto-dispatch pipelines."""
    from autodev.config import load_config
    from autodev.watcher import BoardWatcher

    cfg = load_config(args.config)
    watcher = BoardWatcher(cfg)
    watcher.watch(
        poll_interval=args.interval,
        auto_start=not args.dry_run,
        dry_run=args.dry_run,
    )


def cmd_board(args: argparse.Namespace) -> None:
    """Show my board (In-Progress tickets)."""
    from autodev.config import load_config
    from autodev.watcher import BoardWatcher

    cfg = load_config(args.config)
    watcher = BoardWatcher(cfg)

    status_filter = args.status or "In Progress"
    tickets = watcher.fetch_my_board(status_filter)
    if tickets:
        watcher.display_board(tickets)
    else:
        console.print(f"[dim]No tickets with status '{status_filter}' assigned to you.[/dim]")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="autodev",
        description="AutoDev — Autonomous Developer Agent",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--config", type=str, default=None, help="Path to autodev.yaml config")

    sub = parser.add_subparsers(dest="command", help="Pipeline to execute")

    # develop
    p_dev = sub.add_parser("develop", aliases=["dev", "d"], help="Implement a ticket")
    p_dev.add_argument("ticket", help="Ticket key (e.g., PROJ-5000)")
    p_dev.add_argument("--unattended", "-u", action="store_true", help="Run unattended (no human gates)")
    p_dev.set_defaults(func=cmd_develop)

    # revise
    p_rev = sub.add_parser("revise", aliases=["fix", "update", "rework"], help="Revise an existing PR based on feedback")
    p_rev.add_argument("ticket", help="Ticket key (e.g., PROJ-4860)")
    p_rev.add_argument("feedback", nargs="*", default=None, help="What needs to change")
    p_rev.set_defaults(func=cmd_revise)

    # review
    p_review = sub.add_parser("review", aliases=["rev", "r"], help="Review PRs")
    p_review.add_argument("pr_id", nargs="?", default=None, help="Specific PR ID (optional)")
    p_review.set_defaults(func=cmd_review)

    # ship
    p_ship = sub.add_parser("ship", aliases=["push", "s"], help="Commit, push, create PR")
    p_ship.add_argument("--unattended", "-u", action="store_true")
    p_ship.set_defaults(func=cmd_ship)

    # scan / quality gate
    p_scan = sub.add_parser("scan", aliases=["gate", "qg"], help="Run quality gate")
    p_scan.set_defaults(func=cmd_scan)

    # status / brief
    p_status = sub.add_parser("status", aliases=["brief", "b"], help="Morning brief")
    p_status.set_defaults(func=cmd_status)

    # next
    p_next = sub.add_parser("next", aliases=["n"], help="What should I do next?")
    p_next.set_defaults(func=cmd_next)

    # run (natural language)
    p_run = sub.add_parser("run", help="Execute a natural language command")
    p_run.add_argument("text", nargs="+", help="Natural language instruction")
    p_run.set_defaults(func=cmd_run)

    # smart-ci
    p_sci = sub.add_parser("smart-ci", aliases=["sci", "impact"], help="Intelligent test selection")
    p_sci.add_argument("--commit", "-c", type=str, default=None, help="Git commit SHA to analyze")
    p_sci.add_argument("--ticket", "-t", type=str, default=None, help="Ticket for context")
    p_sci.set_defaults(func=cmd_smart_ci)

    # create-test
    p_ct = sub.add_parser("create-test", aliases=["ct", "new-test"], help="Create a new test suite with AI assistance")
    p_ct.add_argument("description", nargs="*", default=None, help="What the test should cover")
    p_ct.set_defaults(func=cmd_create_test)

    # chat
    p_chat = sub.add_parser("chat", aliases=["c"], help="Interactive chat mode")
    p_chat.set_defaults(func=cmd_chat)

    # journal
    p_journal = sub.add_parser("journal", aliases=["j", "log"], help="Show session journal")
    p_journal.set_defaults(func=cmd_journal)

    # watch (daemon mode)
    p_watch = sub.add_parser("watch", aliases=["daemon", "auto"], help="Watch board & auto-dispatch pipelines")
    p_watch.add_argument("--interval", "-i", type=int, default=120, help="Seconds between board polls (default: 120)")
    p_watch.add_argument("--dry-run", action="store_true", help="Show what would happen without executing")
    p_watch.set_defaults(func=cmd_watch)

    # board
    p_board = sub.add_parser("board", aliases=["my", "tickets"], help="Show my board")
    p_board.add_argument("--status", "-s", type=str, default=None, help="Filter by status (default: 'In Progress')")
    p_board.set_defaults(func=cmd_board)

    args = parser.parse_args()
    _setup_logging(args.verbose)

    if args.command is None:
        _print_banner()
        parser.print_help()
        sys.exit(0)

    if hasattr(args, "func"):
        try:
            args.func(args)
        except EnvironmentError as e:
            console.print(f"[red]\n{e}[/red]")
            sys.exit(1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
