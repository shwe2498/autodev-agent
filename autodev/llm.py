"""LLM engine — the reasoning brain of AutoDev Agent.

Uses LLM tool-calling (OpenAI / Azure OpenAI / Anthropic) to decide which
tools to invoke, then executes them and feeds results back for the next
reasoning step.  This is the autonomous agentic loop.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from autodev.config import AutoDevConfig

log = logging.getLogger("autodev.llm")

# ── System prompt that gives the LLM its identity ──────────────────
SYSTEM_PROMPT = """\
You are **AutoDev**, an autonomous agentic workflow orchestrator for a software \
project. You act — you don't just answer. You have tools to run shell commands, \
read/edit files, call issue tracker and git hosting APIs, and trigger CI builds.

Core principles:
1. Act, don't ask — if you can determine the right action, do it.
2. Chain, don't stop — after one phase, advance to the next automatically.
3. Journal everything — write to the session journal after every action.
4. Self-correct — when something fails, analyze, fix, retry (max {max_retries}).
5. Be proactive — suggest and begin the next logical step.

Environment:
- Workspace: {project_dir}
- Git hosting: {git_host_url}
- Issue tracker: {issue_tracker_url}
- Username: {username}
- Branch limit: {branch_max} chars

Build commands:
- Compile: {compile_cmd}
- Test: {test_cmd}

When you need to perform an action, call the appropriate tool. After each tool \
result, decide the next action. When a pipeline phase is complete, output a \
progress marker like:
  ▸ [PIPELINE] Phase N/M: description
  ✓ [PIPELINE] Phase N/M: result

When all work is done, output a final summary.
"""


def build_system_prompt(cfg: AutoDevConfig, unattended: bool = False) -> str:
    max_retries = (
        cfg.self_correction.max_retries_unattended
        if unattended
        else cfg.self_correction.max_retries_attended
    )
    return SYSTEM_PROMPT.format(
        max_retries=max_retries,
        project_dir=cfg.workspace.project_dir,
        git_host_url=cfg.git_host.base_url,
        issue_tracker_url=cfg.issue_tracker.base_url,
        username=cfg.git.username,
        branch_max=cfg.git.branch_max_length,
        compile_cmd=cfg.build.compile_cmd,
        test_cmd=cfg.build.test_cmd,
    )


# ── Tool definitions for OpenAI function-calling ─────────────────────
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": (
                "Run a shell command in the project workspace. "
                "Returns stdout, stderr, and exit code. "
                "Use for: git, make, curl, test runners, linters, etc."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The shell command to execute.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Working directory (default: project_dir).",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in seconds (default: 300).",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read contents of a file. Provide absolute path or relative to project_dir.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read."},
                    "start_line": {
                        "type": "integer",
                        "description": "1-based start line (default: 1).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "1-based end line (default: end of file).",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to write."},
                    "content": {"type": "string", "description": "Full file content."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Replace an exact string in a file. "
                "old_string must match exactly (including whitespace)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to edit."},
                    "old_string": {"type": "string", "description": "Exact text to find."},
                    "new_string": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "Grep the codebase for a pattern. Returns matching lines with file paths.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Regex pattern to search for.",
                    },
                    "include": {
                        "type": "string",
                        "description": "Glob for files to include (e.g. '*.py').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Max results (default: 50).",
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_tracker_request",
            "description": (
                "Make an issue tracker REST API request (Jira, GitHub Issues, etc.). "
                "Credentials are auto-injected from environment variables."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["GET", "POST", "PUT"],
                        "description": "HTTP method.",
                    },
                    "endpoint": {
                        "type": "string",
                        "description": "API path (e.g., 'issue/PROJ-5000').",
                    },
                    "body": {
                        "type": "string",
                        "description": "JSON body for POST/PUT requests.",
                    },
                    "query_params": {
                        "type": "string",
                        "description": "Query string.",
                    },
                },
                "required": ["method", "endpoint"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_host_request",
            "description": (
                "Make a git hosting REST API request (Bitbucket, GitHub, GitLab). "
                "Credentials auto-injected from environment."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["GET", "POST", "PUT", "DELETE"],
                        "description": "HTTP method.",
                    },
                    "endpoint": {
                        "type": "string",
                        "description": "API path for pull requests, diff, etc.",
                    },
                    "body": {
                        "type": "string",
                        "description": "JSON body for POST/PUT requests.",
                    },
                },
                "required": ["method", "endpoint"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "journal",
            "description": "Append an entry to the session journal (.autodev/session-<date>.md).",
            "parameters": {
                "type": "object",
                "properties": {
                    "entry": {
                        "type": "string",
                        "description": "The journal entry text.",
                    },
                    "pipeline": {
                        "type": "string",
                        "description": "Pipeline name (DEVELOP, REVIEW, SHIP, etc.).",
                    },
                    "phase": {
                        "type": "string",
                        "description": "Current phase (e.g., 'ISSUE_READ', 'COMPILE').",
                    },
                },
                "required": ["entry"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wiki_request",
            "description": (
                "Make a wiki/docs platform REST API request "
                "(Confluence, Notion, etc.). Credentials auto-injected."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["GET", "POST", "PUT"],
                        "description": "HTTP method.",
                    },
                    "endpoint": {
                        "type": "string",
                        "description": "API path.",
                    },
                    "body": {
                        "type": "string",
                        "description": "JSON body for POST/PUT requests.",
                    },
                    "query_params": {
                        "type": "string",
                        "description": "Query string.",
                    },
                },
                "required": ["method", "endpoint"],
            },
        },
    },
    # ── Project-specific tools ──
    {
        "type": "function",
        "function": {
            "name": "list_test_suites",
            "description": "List test suites in the project, optionally filtered by module or pattern.",
            "parameters": {
                "type": "object",
                "properties": {
                    "module_filter": {"type": "string", "description": "Module filter (optional)"},
                    "pattern": {"type": "string", "description": "Regex pattern (optional)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_similar_code",
            "description": "Find code or test files similar to a given file or description.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Name or description to match"},
                    "top_n": {"type": "integer", "description": "Number of results (default: 10)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_affected_tests",
            "description": "Given a list of changed source packages, return which tests are affected.",
            "parameters": {
                "type": "object",
                "properties": {
                    "packages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of changed packages",
                    },
                },
                "required": ["packages"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ci_trigger_build",
            "description": "Trigger a CI build (Jenkins, GitHub Actions, etc.).",
            "parameters": {
                "type": "object",
                "properties": {
                    "branch": {"type": "string", "description": "Branch to build"},
                    "platform": {"type": "string", "description": "Target platform"},
                    "job_name": {"type": "string", "description": "CI job name (optional)"},
                },
                "required": ["branch"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ci_get_build_status",
            "description": "Check the status of a CI build.",
            "parameters": {
                "type": "object",
                "properties": {
                    "build_id": {"type": "string", "description": "Build ID or URL"},
                },
                "required": ["build_id"],
            },
        },
    },
]


class LLMEngine:
    """Agentic LLM engine that drives autonomous decision-making.

    Implements the tool-calling loop:
    1. Send conversation + tools to LLM
    2. LLM returns tool_calls (or text response)
    3. Execute tools, feed results back
    4. Repeat until LLM produces final text response
    """

    def __init__(self, cfg: AutoDevConfig, tool_dispatch: Callable):
        self.cfg = cfg
        self.tool_dispatch = tool_dispatch
        self._client = None
        self._conversation: list[dict[str, Any]] = []

    def _get_client(self):
        """Lazy-initialize the LLM client."""
        if self._client is not None:
            return self._client

        provider = self.cfg.llm.provider
        if provider in ("azure", "openai"):
            from openai import AzureOpenAI, OpenAI

            if provider == "azure":
                self._client = AzureOpenAI(
                    api_key=self.cfg.llm.api_key,
                    azure_endpoint=self.cfg.llm.azure_endpoint,
                    api_version=self.cfg.llm.azure_api_version,
                )
            else:
                self._client = OpenAI(api_key=self.cfg.llm.api_key)
        elif provider == "anthropic":
            from anthropic import Anthropic

            self._client = Anthropic(api_key=self.cfg.llm.api_key)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")

        return self._client

    def run(
        self,
        system_prompt: str,
        user_message: str,
        max_iterations: int = 50,
    ) -> str:
        """Run the agentic tool-calling loop.

        Args:
            system_prompt: Pipeline-specific system prompt with instructions.
            user_message: The user's request or pipeline prompt.
            max_iterations: Safety limit on tool-calling rounds.

        Returns:
            The LLM's final text response (pipeline summary).
        """
        self._conversation = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        for iteration in range(max_iterations):
            log.info("LLM iteration %d/%d", iteration + 1, max_iterations)

            response = self._call_llm()

            # Check if LLM wants to call tools
            if hasattr(response, "tool_calls") and response.tool_calls:
                # Process each tool call
                self._conversation.append(response.model_dump())

                for tool_call in response.tool_calls:
                    fn_name = tool_call.function.name
                    fn_args = json.loads(tool_call.function.arguments)
                    log.info("Tool call: %s(%s)", fn_name, json.dumps(fn_args)[:200])

                    result = self.tool_dispatch(fn_name, fn_args)

                    self._conversation.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": result if isinstance(result, str) else json.dumps(result),
                    })
            else:
                # LLM produced a final text response — pipeline complete
                return response.content or ""

        return "[max iterations reached — pipeline incomplete]"

    def _call_llm(self):
        """Make a single LLM API call with tool definitions."""
        client = self._get_client()
        provider = self.cfg.llm.provider

        if provider in ("azure", "openai"):
            response = client.chat.completions.create(
                model=self.cfg.llm.model,
                messages=self._conversation,
                tools=TOOL_DEFINITIONS,
                tool_choice="auto",
                temperature=self.cfg.llm.temperature,
                max_tokens=self.cfg.llm.max_tokens,
            )
            return response.choices[0].message
        elif provider == "anthropic":
            # Anthropic tool calling
            response = client.messages.create(
                model=self.cfg.llm.model,
                system=self._conversation[0]["content"],
                messages=self._conversation[1:],
                tools=self._convert_tools_for_anthropic(),
                max_tokens=self.cfg.llm.max_tokens,
                temperature=self.cfg.llm.temperature,
            )
            return response
        else:
            raise ValueError(f"Unsupported provider: {provider}")

    def _convert_tools_for_anthropic(self) -> list[dict]:
        """Convert OpenAI tool format to Anthropic format."""
        anthropic_tools = []
        for tool in TOOL_DEFINITIONS:
            fn = tool["function"]
            anthropic_tools.append({
                "name": fn["name"],
                "description": fn["description"],
                "input_schema": fn["parameters"],
            })
        return anthropic_tools
