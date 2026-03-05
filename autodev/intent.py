"""Intent detection — maps natural language to pipelines without LLM cost."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from enum import Enum


class Pipeline(str, Enum):
    DEVELOP = "develop"
    REVISE = "revise"
    REVIEW = "review"
    REVIEW_SINGLE = "review_single"
    QUALITY_GATE = "quality_gate"
    SHIP = "ship"
    BRIEF = "brief"
    NEXT = "next"
    SELF_REVIEW = "self_review"
    FULL_CYCLE = "full_cycle"
    WATCH = "watch"
    BOARD = "board"
    SMART_CI = "smart_ci"
    CREATE_TEST = "create_test"


@dataclass
class Intent:
    pipeline: Pipeline
    ticket: str | None = None       # e.g., "PROJ-5000"
    pr_id: int | None = None        # e.g., 18700
    unattended: bool = False
    feedback: str = ""              # User feedback for REVISE pipeline
    raw_input: str = ""


# Patterns ordered by specificity (most specific first)
_PATTERNS: list[tuple[str, Pipeline]] = [
    # Full cycle
    (r"full\s*cycle\s+(?:on\s+)?(?:[A-Z]+-)?(\d+)", Pipeline.FULL_CYCLE),
    (r"full\s*cycle", Pipeline.FULL_CYCLE),
    # Smart CI — test selection / impact analysis
    (r"smart[- ]?ci\s+(?:[A-Z]+-)?(\d+)", Pipeline.SMART_CI),
    (r"smart[- ]?ci", Pipeline.SMART_CI),
    (r"what\s+(?:tests?\s+)?(?:should|to)\s+(?:I\s+)?run", Pipeline.SMART_CI),
    (r"which\s+(?:tests?|suites?)\s+(?:are\s+)?affected", Pipeline.SMART_CI),
    (r"affected\s+(?:tests?|suites?)", Pipeline.SMART_CI),
    (r"impact\s+analysis", Pipeline.SMART_CI),
    (r"test\s+selection", Pipeline.SMART_CI),
    (r"blast\s*radius", Pipeline.SMART_CI),
    # Create Test — test suite authoring assistant
    (r"create[- ]?test(?:\s+suite)?", Pipeline.CREATE_TEST),
    (r"new\s+test\s+(?:suite|module|class)", Pipeline.CREATE_TEST),
    (r"write\s+(?:a\s+)?test\s+(?:for|suite)", Pipeline.CREATE_TEST),
    (r"help\s+(?:me\s+)?(?:create|write|build)\s+(?:a\s+)?test", Pipeline.CREATE_TEST),
    (r"generate\s+test\s+(?:suite|module)", Pipeline.CREATE_TEST),
    (r"scaffold\s+test", Pipeline.CREATE_TEST),
    # Watch / daemon mode
    (r"watch\s*(?:board|mode)?", Pipeline.WATCH),
    (r"daemon", Pipeline.WATCH),
    (r"auto[- ]?pilot", Pipeline.WATCH),
    # Board
    (r"(?:my\s+)?board", Pipeline.BOARD),
    (r"assigned\s+to\s+me", Pipeline.BOARD),
    (r"in[- ]?progress\s+tickets?", Pipeline.BOARD),
    # Self-review (must be before generic "review")
    (r"self[- ]?review", Pipeline.SELF_REVIEW),
    (r"review\s+(?:my\s+)?own", Pipeline.SELF_REVIEW),
    # Revise / rework (must be before generic "develop")
    (r"(?:revise|rework|update|fix|redo|amend|correct)\s+(?:[A-Z]+-)?(\d+)", Pipeline.REVISE),
    (r"(?:not\s+(?:right|correct|done|as\s+expected)|wrong|redo).*(?:[A-Z]+-)?(\d+)", Pipeline.REVISE),
    (r"^(?:fix|revise|rework|update|amend|correct)\s*[-—:]?\s+", Pipeline.REVISE),
    # Review specific PR
    (r"review\s+(?:PR\s*)?#?(\d{4,})", Pipeline.REVIEW_SINGLE),
    (r"look\s+at\s+(?:PR\s*)?#?(\d{4,})", Pipeline.REVIEW_SINGLE),
    # Develop
    (r"(?:work\s+on|pick\s+up|start|develop|implement)\s+(?:[A-Z]+-)?(\d+)", Pipeline.DEVELOP),
    (r"[A-Z]+-(\d+)", Pipeline.DEVELOP),
    # Review
    (r"review\s*(?:all\s+)?prs?", Pipeline.REVIEW),
    (r"review(?:s)?$", Pipeline.REVIEW),
    (r"check\s+(?:my\s+)?reviews?", Pipeline.REVIEW),
    # Quality gate
    (r"scan\s*(?:my\s+)?(?:changes)?", Pipeline.QUALITY_GATE),
    (r"(?:am\s+I|are\s+we)\s+safe\s+to\s+push", Pipeline.QUALITY_GATE),
    (r"pre[- ]?push\s+check", Pipeline.QUALITY_GATE),
    (r"quality\s*gate", Pipeline.QUALITY_GATE),
    # Ship
    (r"ship\s*(?:it)?", Pipeline.SHIP),
    (r"push\s+(?:my\s+)?changes", Pipeline.SHIP),
    (r"commit\s+and\s+push", Pipeline.SHIP),
    (r"I'?m\s+done", Pipeline.SHIP),
    # Brief
    (r"(?:morning\s+)?brief", Pipeline.BRIEF),
    (r"standup", Pipeline.BRIEF),
    (r"what'?s?\s+(?:my\s+)?status", Pipeline.BRIEF),
    (r"^status$", Pipeline.BRIEF),
    # Next
    (r"what\s+should\s+I\s+do", Pipeline.NEXT),
    (r"what'?s?\s+(?:next|pending)", Pipeline.NEXT),
    (r"^next$", Pipeline.NEXT),
]

_UNATTENDED_MARKERS = re.compile(
    r"\b(?:unattended|--unattended|overnight|while\s+I\s+sleep|hands[- ]?off)\b",
    re.IGNORECASE,
)

_TICKET_PATTERN = re.compile(r"([A-Z]+-\d+)", re.IGNORECASE)
_PR_PATTERN = re.compile(r"(?:PR\s*)?#?(\d{4,6})")


def detect_intent(text: str, project_dir: str | None = None) -> Intent | None:
    """Detect pipeline intent from natural language.

    Args:
        text: User input text.
        project_dir: Path to project workspace (used to infer ticket from
                     the current git branch when no ticket is in the text).

    Returns Intent or None if no match.
    """
    normalized = text.strip()
    unattended = bool(_UNATTENDED_MARKERS.search(normalized))
    clean = _UNATTENDED_MARKERS.sub("", normalized).strip()

    for pattern, pipeline in _PATTERNS:
        m = re.search(pattern, clean, re.IGNORECASE)
        if m:
            ticket = None
            pr_id = None
            feedback = ""

            # Extract ticket ID
            ticket_m = _TICKET_PATTERN.search(clean)
            if ticket_m:
                ticket = ticket_m.group(1).upper()
            elif m.lastindex and pipeline in (
                Pipeline.DEVELOP,
                Pipeline.FULL_CYCLE,
                Pipeline.REVISE,
            ):
                ticket = f"PROJ-{m.group(1)}"

            # For REVISE: if no ticket found, infer from current branch
            if pipeline == Pipeline.REVISE and ticket is None:
                ticket = detect_ticket_from_branch(project_dir)
                if ticket is None:
                    continue

            # For REVISE: store user text as feedback
            if pipeline == Pipeline.REVISE:
                feedback = text.strip()

            # Extract PR ID for single review
            if pipeline == Pipeline.REVIEW_SINGLE and m.lastindex:
                try:
                    pr_id = int(m.group(1))
                except (ValueError, IndexError):
                    pass

            return Intent(
                pipeline=pipeline,
                ticket=ticket,
                pr_id=pr_id,
                unattended=unattended,
                feedback=feedback,
                raw_input=text,
            )

    return None


def detect_ticket_from_branch(project_dir: str | None = None) -> str | None:
    """Detect the ticket ID from the current git branch name.

    Returns ticket key like 'PROJ-4860' or None.
    """
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, timeout=5,
            cwd=project_dir,
        )
        branch = result.stdout.strip()
        m = re.search(r"([A-Z]+-\d+)", branch, re.IGNORECASE)
        if m:
            return m.group(1).upper()
    except (subprocess.TimeoutExpired, OSError):
        pass
    return None
