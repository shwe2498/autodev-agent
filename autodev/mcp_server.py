"""AutoDev MCP Server — exposes tools via Model Context Protocol.

Wraps the AutoDev agent toolset as an MCP server so that other agents and
AI platforms can discover and invoke AutoDev capabilities.

Supports both stdio and SSE transports.

Usage:
    # stdio transport (for local MCP clients like Claude Desktop)
    autodev-mcp

    # SSE transport (for remote/network access)
    autodev-mcp --transport sse --port 8080
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import sys
from pathlib import Path

# Project workspace directory — set via --project-dir, PROJECT_DIR env, or prompt user
_project_dir: str | None = None

log = logging.getLogger("autodev.mcp")


# ---------------------------------------------------------------------------
# API Key authentication
# ---------------------------------------------------------------------------

def _get_api_key() -> str | None:
    """Load the expected API key from environment."""
    return os.environ.get("AUTODEV_API_KEY")


def _check_auth(headers: dict) -> tuple[bool, str]:
    """Validate the request's API key.

    Returns (is_authorized, error_message).
    If AUTODEV_API_KEY is not set, auth is disabled (pass-through).
    """
    expected_key = _get_api_key()
    if not expected_key:
        return True, ""

    provided_key = headers.get("X-AutoDev-API-Key") or headers.get("x-autodev-api-key", "")

    if not provided_key:
        auth_header = headers.get("Authorization") or headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            provided_key = auth_header[7:]

    if not provided_key:
        return False, "Missing API key. Provide X-AutoDev-API-Key header or Authorization: Bearer <key>"

    if hmac.compare_digest(provided_key.encode(), expected_key.encode()):
        return True, ""

    return False, "Invalid API key"


# ---------------------------------------------------------------------------
# MCP protocol constants
# ---------------------------------------------------------------------------
MCP_VERSION = "2024-11-05"
JSONRPC_VERSION = "2.0"

# ---------------------------------------------------------------------------
# Tool definitions — maps AutoDev tools to MCP tool schema
# ---------------------------------------------------------------------------

TOOL_DEFINITIONS = [
    {
        "name": "run_shell",
        "description": "Run a shell command in the project workspace and return output.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute"},
                "cwd": {"type": "string", "description": "Working directory (optional)"},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default: 300)"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read file contents from the project workspace, optionally a line range.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path (absolute or relative to project dir)"},
                "start_line": {"type": "integer", "description": "Start line (1-based, default: 1)"},
                "end_line": {"type": "integer", "description": "End line (1-based, optional)"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file in the project workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "content": {"type": "string", "description": "File content to write"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace exactly one occurrence of old_string with new_string in a file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path"},
                "old_string": {"type": "string", "description": "Exact text to find"},
                "new_string": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "search_code",
        "description": "Search for a pattern across the codebase using ripgrep.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Search pattern (regex)"},
                "path": {"type": "string", "description": "Directory or file to search in (optional)"},
                "file_glob": {"type": "string", "description": "File glob filter, e.g. '*.java' (optional)"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "list_test_suites",
        "description": "List test suites in the project, optionally filtered by pattern.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to match suite names (optional)"},
            },
        },
    },
    {
        "name": "find_similar_code",
        "description": "Find code similar to a given keyword using import-based similarity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "Keyword to search for"},
                "max_results": {"type": "integer", "description": "Number of results (default: 10)"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "get_affected_tests",
        "description": "Given changed files, determine which test suites are affected.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "commit_sha": {"type": "string", "description": "Git commit SHA to analyze (optional)"},
                "changed_files": {"type": "string", "description": "Comma-separated list of changed files (optional)"},
            },
        },
    },
    {
        "name": "get_import_map_summary",
        "description": "Get a summary of the import/dependency map across the project.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "run_pipeline",
        "description": "Execute an AutoDev pipeline (develop, review, ship, smart-ci, create-test, etc.).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pipeline": {
                    "type": "string",
                    "description": "Pipeline name",
                    "enum": [
                        "develop", "revise", "review", "ship", "smart-ci",
                        "create-test", "scan", "status", "next", "watch", "board",
                    ],
                },
                "ticket": {"type": "string", "description": "Ticket ID (for develop/revise)"},
                "pr_id": {"type": "integer", "description": "PR ID (for review)"},
                "text": {"type": "string", "description": "Free-form text input"},
                "unattended": {"type": "boolean", "description": "Run without human gates (default: false)"},
            },
            "required": ["pipeline"],
        },
    },
]


# ---------------------------------------------------------------------------
# Tool dispatcher
# ---------------------------------------------------------------------------

def _get_project_dir() -> str:
    return _project_dir or os.environ.get("PROJECT_DIR", "")


def _dispatch_tool(name: str, arguments: dict) -> str:
    """Dispatch an MCP tool call to the corresponding function."""
    project_dir = _get_project_dir()
    if not project_dir and name not in ("run_shell", "read_file", "write_file", "edit_file", "search_code"):
        return json.dumps({"error": (
            "Project directory not configured. "
            "Start the server with --project-dir /path/to/project "
            "or set PROJECT_DIR environment variable."
        )})

    # Core tools
    if name == "run_shell":
        from autodev.tools.shell import run_shell
        return run_shell(
            command=arguments["command"],
            cwd=arguments.get("cwd"),
            timeout=arguments.get("timeout", 300),
            default_cwd=project_dir or ".",
        )

    if name == "read_file":
        from autodev.tools.files import read_file
        return read_file(
            path=arguments["path"],
            start_line=arguments.get("start_line", 1),
            end_line=arguments.get("end_line"),
        )

    if name == "write_file":
        from autodev.tools.files import write_file
        return write_file(path=arguments["path"], content=arguments["content"])

    if name == "edit_file":
        from autodev.tools.files import edit_file
        return edit_file(
            path=arguments["path"],
            old_string=arguments["old_string"],
            new_string=arguments["new_string"],
        )

    if name == "search_code":
        from autodev.tools.files import search_code
        return search_code(
            pattern=arguments["pattern"],
            path=arguments.get("path"),
            file_glob=arguments.get("file_glob"),
        )

    # Project tools
    if name == "list_test_suites":
        from autodev.tools.project_tools import list_test_suites
        return list_test_suites(pattern=arguments.get("pattern", ""), project_dir=project_dir)

    if name == "find_similar_code":
        from autodev.tools.project_tools import find_similar_code
        return find_similar_code(
            keyword=arguments["keyword"],
            project_dir=project_dir,
            max_results=arguments.get("max_results", 10),
        )

    if name == "get_affected_tests":
        from autodev.tools.project_tools import get_affected_tests
        return get_affected_tests(
            commit_sha=arguments.get("commit_sha"),
            changed_files=arguments.get("changed_files"),
            project_dir=project_dir,
        )

    if name == "get_import_map_summary":
        from autodev.tools.project_tools import get_import_map_summary
        return get_import_map_summary(project_dir=project_dir)

    # Pipeline orchestration
    if name == "run_pipeline":
        return _run_pipeline(arguments)

    return json.dumps({"error": f"Unknown tool: {name}"})


def _run_pipeline(arguments: dict) -> str:
    """Run an AutoDev pipeline via the orchestrator."""
    from autodev.orchestrator import AutoDevOrchestrator
    from autodev.intent import Intent, Pipeline

    pipeline_map = {
        "develop": Pipeline.DEVELOP,
        "revise": Pipeline.REVISE,
        "review": Pipeline.REVIEW,
        "ship": Pipeline.SHIP,
        "smart-ci": Pipeline.SMART_CI,
        "create-test": Pipeline.CREATE_TEST,
        "scan": Pipeline.QUALITY_GATE,
        "status": Pipeline.BRIEF,
        "next": Pipeline.NEXT,
    }

    pipeline_name = arguments["pipeline"]
    pipeline_enum = pipeline_map.get(pipeline_name)
    if not pipeline_enum:
        return json.dumps({"error": f"Unknown pipeline: {pipeline_name}"})

    orch = AutoDevOrchestrator()
    orch.bootstrap()

    intent = Intent(
        pipeline=pipeline_enum,
        ticket=arguments.get("ticket"),
        pr_id=arguments.get("pr_id"),
        unattended=arguments.get("unattended", False),
        raw_input=arguments.get("text", pipeline_name),
    )

    try:
        orch.execute(intent)
        return json.dumps({"status": "completed", "pipeline": pipeline_name})
    except Exception as exc:
        return json.dumps({"status": "error", "pipeline": pipeline_name, "error": str(exc)})


# ---------------------------------------------------------------------------
# JSON-RPC message handling (MCP protocol over stdio)
# ---------------------------------------------------------------------------

def _make_response(req_id, result):
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def _make_error(req_id, code, message):
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": {"code": code, "message": message}}


def _handle_message(msg: dict) -> dict | None:
    """Handle a single JSON-RPC message from the MCP client."""
    method = msg.get("method", "")
    req_id = msg.get("id")
    params = msg.get("params", {})

    if method == "initialize":
        return _make_response(req_id, {
            "protocolVersion": MCP_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "autodev", "version": "1.0.0"},
        })

    if method == "notifications/initialized":
        return None

    if method == "tools/list":
        return _make_response(req_id, {"tools": TOOL_DEFINITIONS})

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        log.info("MCP tools/call: %s(%s)", tool_name, json.dumps(arguments)[:200])

        try:
            result_text = _dispatch_tool(tool_name, arguments)
            return _make_response(req_id, {
                "content": [{"type": "text", "text": result_text}],
                "isError": False,
            })
        except Exception as exc:
            log.exception("Tool %s failed", tool_name)
            return _make_response(req_id, {
                "content": [{"type": "text", "text": f"Error: {exc}"}],
                "isError": True,
            })

    if method == "ping":
        return _make_response(req_id, {})

    return _make_error(req_id, -32601, f"Method not found: {method}")


# ---------------------------------------------------------------------------
# Transports
# ---------------------------------------------------------------------------

def _run_stdio():
    """Run MCP server over stdio (standard transport for local clients)."""
    log.info("AutoDev MCP server started (stdio transport)")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = _make_error(None, -32700, "Parse error")
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        response = _handle_message(msg)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


def _run_sse(host: str, port: int):
    """Run MCP server over SSE (Server-Sent Events) for remote access."""
    from http.server import HTTPServer, BaseHTTPRequestHandler

    class MCPHandler(BaseHTTPRequestHandler):
        def _check_request_auth(self) -> bool:
            authorized, error_msg = _check_auth(dict(self.headers))
            if not authorized:
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("WWW-Authenticate", 'Bearer realm="autodev-mcp"')
                self.end_headers()
                self.wfile.write(json.dumps({"error": error_msg}).encode())
                log.warning("Auth failed from %s: %s", self.client_address[0], error_msg)
                return False
            return True

        def do_POST(self):
            if self.path == "/mcp":
                if not self._check_request_auth():
                    return
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                try:
                    msg = json.loads(body)
                    response = _handle_message(msg)
                    if response:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(json.dumps(response).encode())
                    else:
                        self.send_response(204)
                        self.end_headers()
                except Exception as exc:
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    err = _make_error(None, -32603, str(exc))
                    self.wfile.write(json.dumps(err).encode())
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "healthy", "server": "autodev-mcp"}).encode())
            elif self.path == "/.well-known/agent.json":
                _candidates = [
                    Path(os.environ.get("AGENT_CARD_PATH", "")),
                    Path(__file__).parent.parent / "agent_card.json",
                    Path("/app/agent_card.json"),
                ]
                agent_card_path = next((p for p in _candidates if p.is_file()), None)
                if agent_card_path:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(agent_card_path.read_bytes())
                else:
                    self.send_response(404)
                    self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            log.info(format, *args)

    server = HTTPServer((host, port), MCPHandler)
    log.info("AutoDev MCP server started (SSE transport) on %s:%d", host, port)
    print(f"AutoDev MCP server listening on http://{host}:{port}", file=sys.stderr)
    print(f"  POST /mcp          — MCP JSON-RPC endpoint", file=sys.stderr)
    print(f"  GET  /health       — Health check", file=sys.stderr)
    print(f"  GET  /.well-known/agent.json — Agent card", file=sys.stderr)
    server.serve_forever()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        prog="autodev-mcp",
        description="AutoDev MCP Server — exposes tools via Model Context Protocol",
    )
    parser.add_argument(
        "--transport", choices=["stdio", "sse"], default="stdio",
        help="Transport mode (default: stdio)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="SSE bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8080, help="SSE port (default: 8080)")
    parser.add_argument("--api-key", default=None, help="Set API key (or use AUTODEV_API_KEY env var)")
    parser.add_argument(
        "--project-dir", default=None,
        help="Path to the project workspace (or set PROJECT_DIR env var)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    if args.api_key:
        os.environ["AUTODEV_API_KEY"] = args.api_key

    global _project_dir
    _project_dir = args.project_dir or os.environ.get("PROJECT_DIR")
    if not _project_dir:
        if sys.stdin.isatty():
            _project_dir = input("Enter path to your project workspace: ").strip()
        if not _project_dir:
            log.warning("No project dir configured. Set --project-dir or PROJECT_DIR env var.")
    if _project_dir:
        _project_dir = str(Path(_project_dir).expanduser().resolve())
        os.environ["PROJECT_DIR"] = _project_dir
        log.info("Project workspace: %s", _project_dir)

    if args.transport == "stdio":
        _run_stdio()
    else:
        api_key = _get_api_key()
        if api_key:
            log.info("API key auth ENABLED")
        else:
            log.warning("API key auth DISABLED — set AUTODEV_API_KEY to enable")
        _run_sse(args.host, args.port)


if __name__ == "__main__":
    main()
