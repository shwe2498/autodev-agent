"""AutoDev Orchestrator — wires LLM engine + tools + journal + API clients."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from rich.console import Console

from autodev.config import AutoDevConfig, load_config
from autodev.clients.git_host_client import GitHostClient
from autodev.clients.wiki_client import WikiClient
from autodev.clients.ci_client import CIClient
from autodev.clients.issue_tracker_client import IssueTrackerClient
from autodev.intent import Intent, Pipeline, detect_intent
from autodev.journal import SessionJournal
from autodev.llm import LLMEngine
from autodev.tools.files import edit_file, read_file, search_code, write_file
from autodev.tools.shell import run_shell
from autodev.tools.project_tools import (
    list_test_suites,
    find_similar_code,
    get_affected_tests,
    get_import_map_summary,
)

log = logging.getLogger("autodev")
console = Console()


# ── Pipeline prompt templates ────────────────────────────────────────

PIPELINE_PROMPTS = {
    Pipeline.DEVELOP: """\
Execute the DEVELOP pipeline for ticket {ticket}.

╔══════════════════════════════════════════════════════════════╗
║  FULL DEVELOPER WORKFLOW — BUG OR FEATURE — END TO END      ║
╚══════════════════════════════════════════════════════════════╝

Follow these phases IN ORDER. Do NOT skip any phase.

═══ Phase 1: TICKET_READ ═════════════════════════════════════
  - Fetch {ticket} via issue_tracker_request (GET issue/{ticket}?fields=summary,status,issuetype,priority,description,comment,labels,components,issuelinks,attachment)
  - Parse the ticket: extract summary, type (Bug vs Story/Task), description, acceptance criteria
  - Read ALL comments — they contain design decisions, review feedback, and context
  - Note linked issues (blocks, is-blocked-by, relates-to)
  - Journal: ticket details + type classification (BUG or FEATURE)

═══ Phase 2: WIKI_READ ═══════════════════════════════════════
  - Search wiki for pages related to {ticket}: wiki_search_ticket("{ticket}")
  - For each found page, read its content: wiki_read_page(<page_id>)
  - Look for: design docs, architecture notes, QA reports, test plans
  - If QA reports found (labeled 'qa-report'), extract bugs/issues listed
  - Journal: Wiki context gathered (N pages found, key findings)
  - If no pages found, journal: "No wiki pages for {ticket}"

═══ Phase 3: WORKSPACE_PREP ═══════════════════════════════════
  - Check current branch: run_shell("git branch --show-current")
  - Check for uncommitted changes: run_shell("git status --short")
  - If dirty: stash changes (run_shell("git stash"))
  - Checkout master and pull: run_shell("git checkout master && git pull")
  - Create feature branch: run_shell("git checkout -b feature/{username}/{ticket_num}_<short_desc>")
  - IMPORTANT: Branch name must be ≤ 45 characters. Truncate description if needed.
  - Journal: branch created.

═══ Phase 4: CLASSIFY & ROUTE ════════════════════════════════
  Based on the issue type from Phase 1, take the appropriate path:
  - If Bug → go to Phase 5-BUG
  - If Story/Task/Feature → go to Phase 5-FEATURE

═══ Phase 5-BUG: BUG WORKFLOW ════════════════════════════════
  
  5-BUG.1: REPRODUCE
  - Read the bug description for reproduction steps
  - Search codebase for error messages, stack traces, class names mentioned
  - Try to reproduce: run test cases or scenarios described
  - run_shell("{smoke_test_cmd}") or specific test commands from the ticket
  - Journal: reproduction result (reproducible: yes/no + evidence)

  5-BUG.2: ROOT CAUSE ANALYSIS
  - If reproducible: trace the code path, identify the root cause
  - Use search_code and read_file to follow the logic
  - Identify the exact file(s) and line(s) causing the issue
  - Journal: root cause identified (file, line, explanation)
  
  5-BUG.3: DOCUMENT FINDINGS
  - Add a comment documenting: reproduction steps, root cause, proposed fix
  - issue_tracker_add_comment("{ticket}", "**Root Cause Analysis**\\n\\nReproduced: Yes\\nRoot Cause: <explanation>\\nFix: <proposed approach>")
  - Journal: documented on issue tracker

  5-BUG.4: FIX
  - Implement the fix using edit_file / write_file
  - Follow existing code style and patterns
  - Journal: files modified

  5-BUG.5: VERIFY FIX
  - Re-run the reproduction scenario
  - run_shell("{smoke_test_cmd}") to verify no regression
  - If still broken: analyze, fix again (max {max_retries} retries)
  - If fixed: journal "Bug fix verified" → continue to Phase 6

═══ Phase 5-FEATURE: FEATURE WORKFLOW ════════════════════════

  5-FEAT.1: ANALYZE EXISTING CODE
  - Search codebase for relevant classes, methods, patterns
  - Read related files to understand architecture
  - Trace imports, dependencies, and call chains
  - Look at similar past implementations for patterns
  - Journal: analysis findings + impacted areas

  5-FEAT.2: DESIGN
  - Create an optimal, efficient, low-impact design
  - Consider: backward compatibility, performance, testability, maintainability
  - Write design doc: write_file("{ticket_num}_design.md", ...)
  - Journal: design complete

  5-FEAT.3: PUBLISH DESIGN TO WIKI
  - Create a wiki page with the design:
    wiki_create_page(
      title="Design: {ticket} — <summary>",
      body_html="<h1>Design</h1><p>...</p>",
      labels="{ticket_lower},design"
    )
  - Add issue comment linking to the wiki page:
    issue_tracker_add_comment("{ticket}", "Design document published to wiki: <page_url>\\nPlease review and approve.")
  - Journal: design published to wiki

  5-FEAT.4: WAIT FOR DESIGN APPROVAL
  {design_approval}
  - Journal: approval result

  5-FEAT.5: HANDLE FEEDBACK (if not approved)
  - If rejected or has change requests:
    - Read the feedback comments from issue tracker and wiki
    - Revise the design accordingly
    - Update the wiki page: wiki_request("PUT", ...)
    - Add comment: "Design revised per feedback. Please re-review."
    - Go back to 5-FEAT.4 (max {max_retries} iterations)
  
  5-FEAT.6: IMPLEMENT
  - Implement per the approved design using edit_file / write_file
  - Follow existing code style and patterns
  - Journal: files modified

  5-FEAT.7: SELF-REVIEW
  - Get diff: run_shell("git diff")
  - Review own code: logic, style, tests, security, performance
  - Fix any issues found
  - Journal: self-review findings

═══ Phase 6: QUALITY_SCAN ═════════════════════════════════════
  - Run project quality checks: run_shell("{quality_cmd}")
  - Parse results, classify risk levels
  - Save high-risk items for Phase 8 (CI)
  - Journal: scan results + risk assessment

═══ Phase 7: COMPILE_AND_TEST ════════════════════════════════
  7a: COMPILE
  - Ensure git tags: run_shell("git fetch --tags origin")
  - Classify changed files: run_shell("git diff --name-only HEAD~1")
  - If source files changed: run_shell("{compile_cmd}")
  - If build-script only: lightweight syntax check
  - If shell scripts: run_shell("bash -n <script>")
  - If compile fails: read error, fix code, retry (max {max_retries}).

  7b: TEST
  - If source/test changes: run_shell("{smoke_test_cmd}")
  - If build-script only: skip test. Journal: "Skipped — build-script only"
  - If test fails: check if pre-existing, fix if ours, retry.
  - Journal: compile/test results.

═══ Phase 8: COMMIT ════════════════════════════════════════════
  - Compose commit message: "{ticket} <imperative summary>"
  {commit_gate}
  - run_shell("git add -A && git commit -m '<message>'")
  - Journal: committed.

═══ Phase 9: PUSH ══════════════════════════════════════════════
  - run_shell("git push -u origin <branch>")
  - If rejected: run_shell("git pull --rebase origin master") and retry
  - Journal: pushed.

═══ Phase 10: PR_CREATE ════════════════════════════════════════
  - Create PR via git_host_request POST
  - Include: title, description with ticket link + changes list
  {pr_gate}
  - Link PR to ticket: issue_tracker_link_pr("{ticket}", "<pr_url>")
  - Update ticket status: issue_tracker_transition("{ticket}", "in_review")
  - Journal: PR created + linked + status updated

═══ Phase 11: CI BUILD (MULTI-PLATFORM) ═══════════════════════
  - Trigger builds on all configured platforms simultaneously:
    ci_trigger_all_platforms(branch="<branch>", wait=true)
  - Wait for ALL platforms to complete
  - If ALL pass:
    - Journal: "CI build PASSED"
    - Continue to Phase 12
  - If ANY fails:
    - Get console output for the failed platform
    - Analyze failures: distinguish our failures vs pre-existing
    - Fix our failures, commit, push
    - Re-trigger: ci_trigger_all_platforms(branch="<branch>", wait=true)
    - Retry up to {max_retries} times
    - Journal: failure analysis + actions taken per platform

═══ Phase 12: SELF_REVIEW ═════════════════════════════════════
  - Fetch the PR diff and analyze: logic bugs, style, missing tests, security, performance
  - Score: APPROVE / APPROVE_WITH_COMMENTS / REQUEST_CHANGES
  - Journal: self-review verdict.

═══ Phase 13: PR REVIEW COMMENT LOOP ═════════════════════════
  - Check PR for review comments from team:
    git_host_request("GET", "...pull-requests/<pr_id>/activities")
  - If there are review comments:
    - Read each comment, understand the requested change
    - Fix the code per the reviewer's feedback
    - Commit + push
    - Reply to each comment
    - Journal: "Addressed N review comments"
  - If no comments yet:
    {review_wait}
    - Journal: PR status

═══ Phase 14: QA REPORT CHECK ═════════════════════════════════
  - Search wiki for QA reports: wiki_search_ticket("{ticket}")
  - If QA report found:
    - Read the report: wiki_read_page(<page_id>)
    - Parse any bugs/issues listed
    - For each QA bug: reproduce, root-cause, fix
    - Commit + push the fix
    - Journal: "QA issues addressed"
  - If no QA report: journal "No QA report found"
  - Wait for QA approval:
    {qa_approval}

═══ Phase 15: FINAL REBASE + BUILD ════════════════════════════
  - Rebase on latest master:
    run_shell("git fetch origin && git rebase origin/master")
  - If conflicts: resolve them, continue rebase
  - Push: run_shell("git push --force-with-lease")
  - Trigger final CI build on ALL platforms:
    ci_trigger_all_platforms(branch="<branch>", wait=true)
  - If ALL pass: 
    - issue_tracker_transition("{ticket}", "done")
    - Journal: "COMPLETE — All platforms passed — Ticket DONE"
  - If ANY fails:
    - Analyze + fix + retry (max {max_retries})

═══ PIPELINE COMPLETE ═════════════════════════════════════════
  Print a final summary with:
  - Ticket, branch, PR URL
  - Compile/test results
  - CI build status
  - Self-review verdict
  - QA status
  - Final ticket status
""",

    Pipeline.REVISE: """\
Execute the REVISE pipeline for ticket {ticket}.

╔══════════════════════════════════════════════════════════════╗
║  REVISE — Update an existing PR based on feedback            ║
╚══════════════════════════════════════════════════════════════╝

This ticket already has an implementation and/or a PR. The user wants to
revise the code based on feedback. Do NOT start from scratch.

{revise_feedback}

Follow these phases IN ORDER.

═══ Phase 1: CONTEXT GATHERING ════════════════════════════════
  1a: Re-read the ticket for latest comments/feedback:
    issue_tracker_request("GET", "issue/{ticket}?fields=summary,status,issuetype,description,comment,labels,components")
  - Pay close attention to ALL comments — they contain the feedback on
    what needs to change.

  1b: Find the open PR for this ticket:
    git_host_request("GET", "pull-requests?state=OPEN&direction=OUTGOING")
  - If found, read PR activities and review comments
  - Journal: ticket context + PR feedback gathered

  1c: Search wiki for any updated design docs:
    wiki_search_ticket("{ticket}")

═══ Phase 2: WORKSPACE PREP ═══════════════════════════════════
  - Check current branch: run_shell("git branch --show-current")
  - Find the feature branch: run_shell("git branch -a | grep -i {ticket_num}")
  - If not on the feature branch, checkout it
  - Pull latest: run_shell("git pull --rebase origin master")
  - Journal: on correct branch, up to date

═══ Phase 3: ANALYZE WHAT NEEDS TO CHANGE ═════════════════════
  - Compare the feedback/review comments against the current implementation
  - Use read_file and search_code to understand the current state
  - Get current diff vs master: run_shell("git diff master...HEAD --stat")
  - Identify exactly which files/sections need modification
  - Journal: change plan (files to modify + what to change)

═══ Phase 4: IMPLEMENT REVISIONS ══════════════════════════════
  - Make the required changes using edit_file / write_file
  - Follow existing code style and patterns
  - Address ALL feedback points — don't leave any unresolved
  - Journal: files modified + what was changed

═══ Phase 5: COMPILE & TEST ═══════════════════════════════════
  - Classify changed files: run_shell("git diff --name-only HEAD~1")
  - If source files changed: run_shell("{compile_cmd}")
  - If compile fails: fix and retry (max {max_retries} times)
  - Run smoke test: run_shell("{smoke_test_cmd}")
  - Journal: compile/test results

═══ Phase 6: SELF-REVIEW ══════════════════════════════════════
  - Get full diff: run_shell("git diff master...HEAD")
  - Review own changes against the original feedback
  - Verify all feedback points are addressed
  - Check: logic, style, tests, security, performance
  - Journal: self-review findings

═══ Phase 7: COMMIT & PUSH ════════════════════════════════════
  {commit_gate}
  - Compose commit message: "{ticket} address review feedback: <summary>"
  - run_shell("git add -A && git commit -m '<message>'")
  - Push to update the existing PR:
    run_shell("git push origin HEAD")
  - If push rejected: run_shell("git pull --rebase origin master") and retry
  - Journal: committed and pushed

═══ Phase 8: UPDATE TICKET ════════════════════════════════════
  - Add a comment summarizing what was changed:
    issue_tracker_add_comment("{ticket}", "**Revision pushed**\\n\\nChanges made:\\n<bullet list of changes>\\n\\nAll review feedback addressed.")
  - Journal: Ticket updated

═══ REVISE COMPLETE ═══════════════════════════════════════════
  Print a summary: ticket, branch, what was changed, compile/test status.
""",

    Pipeline.REVIEW: """\
Execute the REVIEW pipeline — review all pending PRs assigned to you.

Phase 1: DISCOVER
  - List open PRs where you are REVIEWER: git_host_request("GET", "pull-requests?state=OPEN&role=REVIEWER&limit=50")
  - Journal: discovered N PRs.

Phase 2: REVIEW_LOOP (for each PR)
  - Fetch PR diff via git_host_request
  - Extract ticket from branch name and fetch context
  - Search wiki for related pages: wiki_search_ticket("<ticket>")
  - Analyze: logic bugs, style issues, missing tests, security, performance
  - Score: APPROVE / APPROVE_WITH_COMMENTS / REQUEST_CHANGES
  - Write report to .reviews/<ticket>-review.md
  - Journal: verdict.

Phase 3: SUMMARY
  - Print summary table of all reviewed PRs.
""",

    Pipeline.REVIEW_SINGLE: """\
Review PR #{pr_id}.

- Fetch PR details: git_host_request("GET", "pull-requests/{pr_id}")
- Fetch PR diff: git_host_request("GET", "pull-requests/{pr_id}/diff")
- Extract ticket from branch name, fetch with issue_tracker_request
- Search wiki for design docs: wiki_search_ticket("<ticket>")
- Analyze: logic, style, tests, security, performance
- Score and write report to .reviews/
- Journal: verdict.
""",

    Pipeline.QUALITY_GATE: """\
Execute the QUALITY_GATE pipeline — check if changes are safe to push.

Phase 1: CHANGES_CHECK
  - run_shell("git status && git diff --stat")
  - If no changes: tell user, suggest REVIEW or DEVELOP.

Phase 2: QUALITY_SCAN
  - Run quality checks: run_shell("{quality_cmd}")
  - Parse results, journal risk report.

Phase 3: COMPILE_CHECK
  - Classify changed files (git diff --name-only)
  - Source files → run_shell("{compile_cmd}")
  - Build scripts → syntax check
  - Shell → bash -n

Phase 4: SMOKE_TEST (if source changes)
  - run_shell("{smoke_test_cmd}")
  - If high-risk areas flagged: also run those tests.

Phase 5: CI_CHECK (if branch is pushed)
  - Check latest CI build status: ci_get_build_status()
  - Report build health

Phase 6: RECOMMENDATION
  - All LOW + compile OK + tests OK + CI OK: "Safe to push."
  - HIGH/MEDIUM risks: "Run these test suites first: <list>"
  - Compile/test failed: "Fix failures first."
""",

    Pipeline.SHIP: """\
Execute the SHIP pipeline — commit, push, create PR, trigger CI.

Phase 1: PRE_FLIGHT
  - Verify on feature branch (not master)
  - Check for uncommitted changes

Phase 2: QUALITY_SCAN
  - Run quality scanner, report risks.

Phase 3: COMPILE_VERIFY
  - Classify files, compile or syntax check as appropriate.
  - If fails → STOP.

Phase 4: STAGE_AND_COMMIT
  - git diff --stat, compose commit message {commit_gate}
  - git add -A && git commit

Phase 5: PUSH
  - Verify branch name is within length limit
  - git push -u origin <branch>
  - If rejected: pull --rebase, retry.

Phase 6: PR_CHECK
  - Check if PR exists. If not, create one via git_host_request.
  - Link PR to ticket: issue_tracker_link_pr("<ticket>", "<pr_url>")
  - Transition ticket: issue_tracker_transition("<ticket>", "in_review")

Phase 7: CI_TRIGGER
  - Trigger CI build: ci_trigger_build(branch="<branch>")
  - Journal: build triggered

Phase 8: SELF_REVIEW
  - Auto-review own diff, report issues.
""",

    Pipeline.BRIEF: """\
Execute the BRIEF pipeline — show current status.

Phase 1: WORKSPACE_STATE
  - run_shell("git branch --show-current && git status --short && git log --oneline -3")
  - run_shell("git stash list")

Phase 2: OPEN_PRS_TO_REVIEW
  - git_host_request("GET", "pull-requests?state=OPEN&role=REVIEWER&limit=20")

Phase 3: MY_OPEN_PRS
  - git_host_request("GET", "pull-requests?state=OPEN&role=AUTHOR&limit=20")

Phase 4: CI_STATUS
  - Check latest CI build
  - Report build health

Phase 5: MY_BOARD
  - Fetch my In-Progress tickets: issue_tracker_request("POST", "search/jql", body)

Phase 6: REPORT
  - Print a clean morning brief with all gathered info.
""",

    Pipeline.NEXT: """\
Analyze current state and suggest the most impactful next action.

1. Check for uncommitted changes
2. Check issue tracker board for In-Progress tickets
3. Check for PRs to review
4. Check PR review comments on my authored PRs
5. Check CI build status
6. Suggest and offer to start the most useful action.
""",

    Pipeline.SELF_REVIEW: """\
Self-review the current branch against master.

- Determine current branch
- Get diff: run_shell("git diff master...HEAD")
- Analyze: logic, style, tests, security, performance
- Report findings.
""",

    Pipeline.FULL_CYCLE: """\
Execute FULL_CYCLE for ticket {ticket}:
1. Run the complete DEVELOP pipeline (all phases)
2. Then SELF_REVIEW
3. Then BRIEF

This is end-to-end: one instruction, full lifecycle.
""",

    Pipeline.SMART_CI: """\
Execute the SMART_CI pipeline — Intelligent Test Selection.

╔══════════════════════════════════════════════════════════════╗
║  SMART-CI — Determine which test suites to run               ║
╚══════════════════════════════════════════════════════════════╝

Context: {raw_input}

Follow these phases IN ORDER.

═══ Phase 1: GATHER CHANGES ═══════════════════════════════════
  - Determine what changed:
    • If a commit SHA was provided, use get_affected_tests(commit_sha="<sha>")
    • Otherwise: run_shell("git diff --name-only master...HEAD")
      then pass the file list to get_affected_tests(changed_files="<comma-list>")
  - Parse the result: affected suites, changed packages, infrastructure files
  - Journal: changes gathered

═══ Phase 2: CLASSIFY RISK ════════════════════════════════════
  Based on the analysis:
  - SURGICAL: <=5 suites affected, no infra files → run only those suites
  - MODERATE: 6-20 suites affected → run affected + their neighbours
  - INFRASTRUCTURE: build scripts / configs changed → full regression recommended
  - CROSS-CUTTING: base packages changed → wide blast radius
  Journal: risk classification + rationale

═══ Phase 3: ENRICH WITH HISTORY (optional) ═══════════════════
  For each affected suite, check historical data if available.
  - Flag flaky suites
  - If history unavailable, skip gracefully
  Journal: history data (or skipped)

═══ Phase 4: CONTEXT FROM TICKET (optional) ═══════════════════
  If a ticket was provided:
  - issue_tracker_request("GET", "issue/{ticket}?fields=summary,description,components,labels")
  - Use component/label info to validate suite selection
  Journal: ticket context (or skipped)

═══ Phase 5: RECOMMENDATION ═══════════════════════════════════
  Output a clear recommendation:
  - Risk level: SURGICAL / MODERATE / INFRASTRUCTURE / CROSS-CUTTING
  - Suites to run (with rationale per suite)
  - Suites to skip (and why — e.g., not affected)
  - Flaky suite warnings
  - Infrastructure risk warnings
  - Suggested CI command: ci_trigger_build(branch="<branch>", test_suites="<list>")
  Journal: recommendation complete
""",

    Pipeline.CREATE_TEST: """\
Execute the CREATE_TEST pipeline — Test Suite Authoring Assistant.

╔══════════════════════════════════════════════════════════════╗
║  CREATE-TEST — Generate a new test suite                     ║
╚══════════════════════════════════════════════════════════════╝

User request: {raw_input}

Follow these phases IN ORDER.

═══ Phase 1: DISCOVER ═════════════════════════════════════════
  1a: Find similar existing suites:
    - list_test_suites(pattern="<relevant keyword>")
    - For the top 2-3 matches, examine their structure
    - Read a representative test class to understand the pattern
    - Journal: similar suites found + structural patterns observed

  1b: Discover available helpers:
    - Search for helper/utility classes in the test framework
    - Note which helper classes are useful for this test
    - Journal: available helpers listed

  1c: Understand the product area:
    - Search codebase for relevant classes or APIs
    - Journal: product area understood

═══ Phase 2: DESIGN ═══════════════════════════════════════════
  Design the new test suite:
  - Suite name (following project naming convention)
  - Base class to extend
  - Key annotations / decorators
  - Test methods with descriptive names
  - Which helpers to use
  - Expected inputs and outputs
  Journal: design documented
  Output the design and ask for user confirmation before proceeding.

═══ Phase 3: SCAFFOLD ═════════════════════════════════════════
  Create the directory structure and skeleton files.
  Journal: directories created

═══ Phase 4: GENERATE ═════════════════════════════════════════
  Generate the test class(es):
  - write_file(path="<suite>/<TestClass>", content="...")
  - Follow patterns from Phase 1
  - Include proper imports, class structure, comments
  Journal: test files generated

═══ Phase 5: VALIDATE ═════════════════════════════════════════
  - Compile check: run_shell("{compile_cmd}")
  - If compile fails: read error, fix, retry (max {max_retries})
  - Verify the suite appears in the suite list
  Journal: validation result

═══ Phase 6: SUMMARY ══════════════════════════════════════════
  Output:
  - Files created (with paths)
  - Suite name, base class, test methods
  - How to run
  - Next steps
  Journal: pipeline complete
""",
}


class AutoDevOrchestrator:
    """The main orchestrator that coordinates everything."""

    # ── Write-protection for external services ────────────────────────
    # In attended mode, will NOT create, update, or modify anything on
    # external services without explicit user confirmation.
    # In unattended (autonomous) mode, writes are auto-approved.

    _WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

    def _confirm_external_write(
        self,
        service: str,
        action: str,
        details: str = "",
    ) -> tuple[bool, str]:
        """Gate for external service write operations.

        In unattended mode: auto-approve.
        In attended mode: prompt the user.

        Returns:
            (approved, message)
        """
        if self._unattended:
            log.info("[UNATTENDED] Auto-approved %s write: %s", service, action)
            return True, "auto-approved (unattended)"

        console.print()
        console.print(f"[bold yellow]=== {service} write confirmation ===[/bold yellow]")
        console.print(f"  Action : [cyan]{action}[/cyan]")
        if details:
            shown = details if len(details) <= 500 else details[:500] + "..."
            console.print(f"  Details: [dim]{shown}[/dim]")
        console.print()
        console.print("  [green]y/yes[/green]  — approve this write")
        console.print("  [red]n/no[/red]    — skip (operation will NOT be performed)")
        console.print()

        try:
            answer = console.input("[bold cyan]Approve? (y/n): [/bold cyan]").strip().lower()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[yellow]Interrupted — skipping write.[/yellow]")
            return False, "user interrupted"

        if answer in ("y", "yes", "approve"):
            return True, "user approved"
        return False, "user declined"

    def _guarded_issue_tracker_request(
        self, method: str, endpoint: str, body: str | None = None,
        query_params: str | None = None,
    ) -> str:
        """Issue tracker request with write-protection gate."""
        if method.upper() in self._WRITE_METHODS:
            ok, reason = self._confirm_external_write(
                "Issue Tracker",
                f"{method.upper()} {endpoint}",
                body or "",
            )
            if not ok:
                return f"[skipped] Issue Tracker {method} {endpoint} — {reason}"
        return self.issue_tracker.request(method, endpoint, body, query_params)

    def _guarded_issue_tracker_transition(self, ticket_key: str, target_status: str) -> str:
        ok, reason = self._confirm_external_write(
            "Issue Tracker", f"Transition {ticket_key} -> {target_status}",
        )
        if not ok:
            return f"[skipped] Transition {ticket_key} -> {target_status} — {reason}"
        return self.issue_tracker.transition(ticket_key, target_status)

    def _guarded_issue_tracker_add_comment(self, ticket_key: str, comment: str) -> str:
        ok, reason = self._confirm_external_write(
            "Issue Tracker", f"Add comment to {ticket_key}", comment,
        )
        if not ok:
            return f"[skipped] Comment on {ticket_key} — {reason}"
        return self.issue_tracker.add_comment(ticket_key, comment)

    def _guarded_issue_tracker_link_pr(self, ticket_key: str, pr_url: str) -> str:
        ok, reason = self._confirm_external_write(
            "Issue Tracker", f"Link PR to {ticket_key}", pr_url,
        )
        if not ok:
            return f"[skipped] Link PR to {ticket_key} — {reason}"
        # Add as remote link
        body = json.dumps({
            "object": {
                "url": pr_url,
                "title": f"PR: {pr_url.split('/')[-1]}",
            },
        })
        return self.issue_tracker.request("POST", f"issue/{ticket_key}/remotelink", body=body)

    def _guarded_git_host_request(
        self, method: str, endpoint: str, body: str | None = None,
    ) -> str:
        """Git host request with write-protection gate."""
        if method.upper() in self._WRITE_METHODS:
            ok, reason = self._confirm_external_write(
                "Git Host",
                f"{method.upper()} {endpoint}",
                body or "",
            )
            if not ok:
                return f"[skipped] Git Host {method} {endpoint} — {reason}"
        return self.git_host.request(method, endpoint, body)

    def _guarded_wiki_request(
        self, method: str, endpoint: str, body: str | None = None,
        query_params: str | None = None,
    ) -> str:
        """Wiki request with write-protection gate."""
        if method.upper() in self._WRITE_METHODS:
            ok, reason = self._confirm_external_write(
                "Wiki",
                f"{method.upper()} {endpoint}",
                body or "",
            )
            if not ok:
                return f"[skipped] Wiki {method} {endpoint} — {reason}"
        return self.wiki.request(method, endpoint, body, query_params)

    def _guarded_wiki_create_page(
        self, title: str, body_html: str, labels: str | None = None,
    ) -> str:
        ok, reason = self._confirm_external_write(
            "Wiki", f"Create page: {title}",
            f"Labels: {labels or '(none)'}\nBody length: {len(body_html)} chars",
        )
        if not ok:
            return json.dumps({"skipped": True, "reason": reason})
        return self.wiki.create_page(
            title=title,
            body_html=body_html,
            labels=labels.split(",") if labels else None,
        )

    # ── End write-protection ─────────────────────────────────────────

    def __init__(self, cfg: AutoDevConfig | None = None, config_path: str | None = None):
        self.cfg = cfg or load_config(config_path)
        self._unattended = False
        self.journal = SessionJournal(self.cfg.workspace.journal_path)
        self.issue_tracker = IssueTrackerClient(self.cfg.issue_tracker)
        self.git_host = GitHostClient(self.cfg.git_host)
        self.wiki = WikiClient(self.cfg.issue_tracker)
        self.ci = CIClient(self.cfg.ci)

        # Build tool executor map — all tools the LLM can call
        self.tool_executor = {
            # ── Core tools ──
            "run_shell": lambda command, cwd=None, timeout=300: run_shell(
                command, cwd=cwd, timeout=timeout,
                default_cwd=self.cfg.workspace.project_dir,
            ),
            "read_file": read_file,
            "write_file": write_file,
            "edit_file": edit_file,
            "search_code": search_code,

            # ── Issue tracker tools (write-protected in attended mode) ──
            "issue_tracker_request": lambda method, endpoint, body=None, query_params=None: (
                self._guarded_issue_tracker_request(method, endpoint, body, query_params)
            ),
            "issue_tracker_transition": lambda ticket_key, target_status: (
                self._guarded_issue_tracker_transition(ticket_key, target_status)
            ),
            "issue_tracker_add_comment": lambda ticket_key, comment: (
                self._guarded_issue_tracker_add_comment(ticket_key, comment)
            ),
            "issue_tracker_link_pr": lambda ticket_key, pr_url: (
                self._guarded_issue_tracker_link_pr(ticket_key, pr_url)
            ),

            # ── Git host tools (write-protected in attended mode) ──
            "git_host_request": lambda method, endpoint, body=None: (
                self._guarded_git_host_request(method, endpoint, body)
            ),

            # ── Wiki tools (write-protected in attended mode) ──
            "wiki_request": lambda method, endpoint, body=None, query_params=None: (
                self._guarded_wiki_request(method, endpoint, body, query_params)
            ),
            "wiki_search_ticket": lambda ticket_key, max_results=10: (
                json.dumps(self.wiki.search_by_ticket(ticket_key, max_results))
            ),
            "wiki_create_page": lambda title, body_html, labels=None: (
                self._guarded_wiki_create_page(title, body_html, labels)
            ),
            "wiki_read_page": lambda page_id: (
                json.dumps(self.wiki.get_page(page_id))
            ),

            # ── CI tools ──
            "ci_request": lambda method, path, body=None, query_params=None: (
                self.ci.request(method, path, body, query_params)
            ),
            "ci_trigger_build": lambda branch, platform=None, test_suites=None, job_name=None: (
                self.ci.trigger_build(
                    job_name=job_name,
                    branch=branch,
                    platform=platform,
                    parameters={"TEST_SUITES": test_suites} if test_suites else None,
                )
            ),
            "ci_trigger_all_platforms": lambda branch, wait=True, job_name=None: (
                json.dumps(self.ci.trigger_all_platforms(branch=branch, job_name=job_name))
            ),
            "ci_get_build_status": lambda build_url="": (
                json.dumps(self.ci.get_build_status(build_url)) if build_url
                else self.ci.get_console_output()
            ),

            # ── Project tools ──
            "list_test_suites": lambda pattern="", project_dir=None: (
                list_test_suites(
                    pattern=pattern,
                    project_dir=project_dir or self.cfg.workspace.project_dir,
                )
            ),
            "find_similar_code": lambda keyword, project_dir=None, max_results=10: (
                find_similar_code(
                    keyword=keyword,
                    project_dir=project_dir or self.cfg.workspace.project_dir,
                    max_results=max_results,
                )
            ),
            "get_affected_tests": lambda commit_sha=None, changed_files=None, project_dir=None: (
                get_affected_tests(
                    commit_sha=commit_sha,
                    changed_files=changed_files,
                    project_dir=project_dir or self.cfg.workspace.project_dir,
                )
            ),
            "get_import_map_summary": lambda project_dir=None: (
                get_import_map_summary(
                    project_dir=project_dir or self.cfg.workspace.project_dir,
                )
            ),

            # ── Approval tools ──
            "wait_for_approval": lambda ticket_key, timeout=7200: (
                json.dumps({"status": "approval_pending", "ticket": ticket_key})
            ),

            # ── Journal ──
            "journal": lambda entry, pipeline=None, phase=None: (
                self.journal.log(entry, pipeline, phase)
            ),
        }

    def bootstrap(self) -> dict[str, tuple[bool, str]]:
        """Run session bootstrap — verify all APIs. Returns status dict."""
        console.print("[bold cyan]AutoDev Session Bootstrap[/bold cyan]")

        results = {}

        # Issue Tracker
        ok, msg = self.issue_tracker.verify()
        results["issue_tracker"] = (ok, msg)
        status = "+" if ok else "x"
        console.print(f"  {status} {msg}")

        # Git Host
        ok, msg = self.git_host.verify()
        results["git_host"] = (ok, msg)
        status = "+" if ok else "x"
        console.print(f"  {status} {msg}")

        # Wiki
        ok, msg = self.wiki.verify()
        results["wiki"] = (ok, msg)
        status = "+" if ok else "x"
        console.print(f"  {status} {msg}")

        # CI
        ok, msg = self.ci.verify()
        results["ci"] = (ok, msg)
        status = "+" if ok else "x"
        console.print(f"  {status} {msg}")

        # Workspace
        branch = run_shell(
            "git branch --show-current",
            default_cwd=self.cfg.workspace.project_dir,
        ).strip().splitlines()[0] if True else ""
        dirty = run_shell(
            "git status --short | wc -l",
            default_cwd=self.cfg.workspace.project_dir,
        ).strip().splitlines()[0] if True else "?"
        console.print(f"  + Workspace: branch={branch}, dirty files={dirty}")
        results["workspace"] = (True, f"branch={branch}, dirty={dirty}")

        self.journal.log("Session bootstrap complete", phase="BOOTSTRAP")
        return results

    def execute(self, intent: Intent) -> str:
        """Execute a pipeline based on detected intent."""
        pipeline = intent.pipeline
        unattended = intent.unattended
        self._unattended = unattended

        mode_tags = []
        if unattended:
            mode_tags.append("unattended")
        mode_str = f" [dim]({', '.join(mode_tags)})[/dim]" if mode_tags else ""

        console.print(
            f"\n[bold green]> Pipeline: {pipeline.value.upper()}[/bold green]"
            + mode_str
        )

        self.journal.start_pipeline(
            pipeline.value.upper(),
            context=intent.ticket or (f"PR #{intent.pr_id}" if intent.pr_id else ""),
        )

        # Build the prompt for the LLM
        prompt = self._build_prompt(intent)

        # Create LLM engine for this execution
        engine = LLMEngine(
            cfg=self.cfg,
            tool_executor=self.tool_executor,
            unattended=unattended,
        )
        engine.set_output_callback(lambda text: console.print(text))

        # Inject pipeline-specific context
        if intent.ticket:
            engine.inject_context(
                "system",
                f"Target ticket: {intent.ticket}. "
                f"This is a {'unattended' if unattended else 'attended'} run.",
            )

        # Run the agentic loop
        result = engine.run(prompt)

        # Log completion
        self.journal.log(
            f"Pipeline {pipeline.value.upper()} COMPLETE",
            pipeline=pipeline.value.upper(),
            phase="COMPLETE",
        )

        # Morning summary for unattended runs
        if unattended:
            self.journal.write_morning_summary(
                status="COMPLETE" if "[INCOMPLETE]" not in result else "INCOMPLETE",
                ticket=intent.ticket or "",
                action_needed="Review the session journal for auto-decisions.",
            )

        console.print(f"\n[bold green]= Pipeline {pipeline.value.upper()} COMPLETE =[/bold green]")
        console.print(f"[dim]LLM tokens used: {engine.total_tokens}[/dim]")

        return result

    def execute_from_text(self, text: str) -> str:
        """Detect intent from text and execute."""
        from autodev.intent import detect_ticket_from_branch

        intent = detect_intent(text, project_dir=self.cfg.workspace.project_dir)
        if intent is None:
            # Fall back to raw LLM chat with workspace context + guardrails
            console.print("[dim]No pipeline detected — running as free-form chat...[/dim]")

            branch = run_shell(
                "git branch --show-current",
                default_cwd=self.cfg.workspace.project_dir,
            ).strip().splitlines()[0] if True else ""
            ticket = detect_ticket_from_branch(self.cfg.workspace.project_dir)
            dirty = run_shell(
                "git diff --stat HEAD",
                default_cwd=self.cfg.workspace.project_dir,
            ).strip()

            context_lines = [
                f"Current branch: {branch}",
                f"Current ticket: {ticket or 'unknown'}",
            ]
            if dirty:
                context_lines.append(f"Uncommitted changes:\n{dirty}")

            context_msg = "\n".join(context_lines)

            engine = LLMEngine(
                cfg=self.cfg,
                tool_executor=self.tool_executor,
            )
            engine.set_output_callback(lambda text: console.print(text))
            engine.inject_context("system", (
                f"WORKSPACE CONTEXT:\n{context_msg}\n\n"
                "GUARDRAILS — you MUST follow these rules:\n"
                f"1. ONLY edit files inside the project source tree "
                f"({self.cfg.workspace.project_dir}). "
                "NEVER edit system or infrastructure files.\n"
                "2. Do NOT run full test suites or long-running builds unless "
                "the user explicitly asks for them.\n"
                "3. Focus on the code change requested. Read the relevant files, "
                "make the edit, and report what you changed.\n"
                "4. If the user describes a bug fix or code change, treat it as "
                "a REVISE task on the current branch.\n"
            ))
            return engine.run(text)
        return self.execute(intent)

    def _build_prompt(self, intent: Intent) -> str:
        """Build the full prompt for the LLM from pipeline template + intent."""
        template = PIPELINE_PROMPTS.get(intent.pipeline, "Execute the requested task.")

        max_retries = (
            self.cfg.self_correction.max_retries_unattended
            if intent.unattended
            else self.cfg.self_correction.max_retries_attended
        )

        # Gate behavior changes based on attended/unattended
        if intent.unattended:
            design_gate = '- [UNATTENDED] Auto-approve design. Journal: "[UNATTENDED] Design auto-approved"'
            commit_gate = '- [UNATTENDED] Auto-compose commit message from ticket summary.'
            pr_gate = '- [UNATTENDED] Auto-target master.'
            design_approval = (
                '- [UNATTENDED] Auto-approve design. Journal: "[UNATTENDED] Design auto-approved"\n'
                '  - Skip waiting for human approval. Proceed directly to implementation.'
            )
            review_wait = (
                '- [UNATTENDED] Do not wait for review comments. Continue to next phase.\n'
                '  - Journal: "Unattended run — skipping review comment wait"'
            )
            qa_approval = (
                '- [UNATTENDED] Do not wait for QA approval. Continue to rebase.\n'
                '  - Journal: "Unattended run — skipping QA approval wait"'
            )
        else:
            design_gate = "- IMPORTANT: Output the design and ask user for approval before proceeding."
            commit_gate = "- Output the proposed commit message and ask user for confirmation."
            pr_gate = "- Output PR details and ask user for confirmation."
            design_approval = (
                '- Wait for design approval on the issue tracker:\n'
                '    wait_for_approval("{ticket}", timeout=7200)\n'
                '  - If approved: proceed to implementation\n'
                '  - If rejected: go to 5-FEAT.5 (handle feedback)\n'
                '  - If timed_out: notify user, pause for manual approval'
            )
            review_wait = (
                '- Wait for review comments (poll every 5 minutes, up to 30 minutes):\n'
                '  - git_host_request("GET", "...pull-requests/<pr_id>/activities")\n'
                '  - If new comments appear, process them\n'
                '  - If no comments after 30 min: journal "No review comments yet"'
            )
            qa_approval = (
                '- Wait for QA approval:\n'
                '    wait_for_approval("{ticket}", timeout=7200)\n'
                '  - If approved: proceed to final rebase\n'
                '  - If no QA report and no approval: continue anyway with note'
            )

        ticket_num = ""
        ticket_lower = ""
        if intent.ticket:
            ticket_num = intent.ticket.split("-")[-1]
            ticket_lower = intent.ticket.lower().replace("-", "-")

        # Build revise_feedback context for REVISE pipeline
        if intent.feedback:
            revise_feedback = (
                f"USER FEEDBACK (what needs to change):\n"
                f"  \"{intent.feedback}\"\n"
                f"  Use this as primary guidance for what to revise."
            )
        else:
            revise_feedback = (
                "No explicit feedback provided — read issue tracker comments and PR review\n"
                "  comments to determine what needs to change."
            )

        return template.format(
            ticket=intent.ticket or "?",
            ticket_num=ticket_num,
            ticket_lower=ticket_lower,
            pr_id=intent.pr_id or "?",
            username=self.cfg.git.username,
            quality_cmd=self.cfg.build.quality_cmd,
            compile_cmd=self.cfg.build.compile_cmd,
            smoke_test_cmd=self.cfg.build.smoke_test_cmd,
            max_retries=max_retries,
            design_gate=design_gate,
            commit_gate=commit_gate,
            pr_gate=pr_gate,
            design_approval=design_approval,
            review_wait=review_wait,
            qa_approval=qa_approval,
            revise_feedback=revise_feedback,
            raw_input=intent.raw_input,
            project_dir=self.cfg.workspace.project_dir,
        )
