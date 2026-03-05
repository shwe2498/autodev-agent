# AutoDev Agent

**Autonomous developer agent that orchestrates the full software development lifecycle — from ticket to merged PR.**

AutoDev Agent is an agentic CLI tool powered by LLM function-calling that automates coding workflows end-to-end. It reads tickets, writes code, runs tests, opens pull requests, responds to review feedback, and publishes documentation — all with configurable human-in-the-loop guardrails.

---

## Architecture

```
┌────────────────────────────────────────────────────────┐
│                   AutoDev Agent                        │
│                                                        │
│  ┌──────────┐   ┌──────────────┐   ┌───────────────┐  │
│  │  CLI /   │──▶│ Orchestrator │──▶│  LLM Engine   │  │
│  │  REPL    │   │ (12 pipelines)│  │ (tool-calling │  │
│  └──────────┘   └──────┬───────┘   │  loop)        │  │
│                        │           └───────┬───────┘  │
│                        ▼                   │          │
│  ┌─────────────────────────────────────────▼───────┐  │
│  │                  Tool Layer (29 tools)           │  │
│  │  ┌─────────┐ ┌──────────┐ ┌─────────┐ ┌──────┐ │  │
│  │  │ Git Host│ │ Issue    │ │  CI     │ │ Wiki │ │  │
│  │  │ Client  │ │ Tracker  │ │ Client  │ │Client│ │  │
│  │  └─────────┘ └──────────┘ └─────────┘ └──────┘ │  │
│  │  ┌─────────────────┐  ┌──────────────────────┐  │  │
│  │  │ Shell / Files    │  │ Project Analysis     │  │  │
│  │  │ (read, write,    │  │ (import maps, test   │  │  │
│  │  │  edit, search)   │  │  selection, similar  │  │  │
│  │  └─────────────────┘  │  code discovery)     │  │  │
│  │                        └──────────────────────┘  │  │
│  └──────────────────────────────────────────────────┘  │
│                                                        │
│  ┌──────────────────────────────────────────────────┐  │
│  │            MCP Server (stdio / SSE)              │  │
│  │  JSON-RPC 2.0  •  API-key auth  •  Docker-ready │  │
│  └──────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────┘
```

## Key Features

### 12 Orchestration Pipelines

| Pipeline | Description |
|----------|-------------|
| `develop` | Full ticket implementation — fetch → branch → code → test → commit → PR |
| `revise` | Incorporate PR review feedback, re-run tests, force-push |
| `review` | Autonomous code review of all open PRs |
| `review-single` | Targeted review of a specific PR |
| `ship` | Commit, push, create PR, trigger CI, publish wiki docs |
| `smart-ci` | Intelligent test selection — only run tests affected by changes |
| `create-test` | AI-assisted test suite authoring with similar-code discovery |
| `quality-gate` | Pre-push checks (compile, test, lint) with auto-fix |
| `status` | Morning brief — workspace state, PRs, CI, board overview |
| `next` | Suggest the most impactful next action |
| `self-review` | Agent reviews its own pending changes |
| `full-cycle` | develop → self-review → ship in a single pass |

### 29 Tools

The LLM engine has access to tools covering:

- **Shell & File Operations** — `run_shell`, `read_file`, `write_file`, `edit_file`, `search_code`
- **Issue Tracker** — fetch tickets, add comments, transition status
- **Git Hosting** — list/create PRs, get diffs, push branches
- **CI Server** — trigger builds, poll status, fetch console output
- **Wiki/Docs** — search, create, and update documentation pages
- **Project Analysis** — import-map construction, Jaccard-similarity test discovery, affected-test inference

### MCP Protocol Server

Exposes all tools via the **Model Context Protocol** (MCP 2024-11-05):
- **Transports:** `stdio` (local) and `SSE` (remote, Docker-ready)
- **Auth:** API-key header (`X-AutoDev-API-Key`)
- **Endpoints:** `/health`, `/.well-known/agent.json`, `/sse`, `/messages`

### Safety Guardrails

- **Write protection gates** — external service writes (issue tracker, git host, wiki) require explicit confirmation in attended mode
- **Self-correction loops** — automatic retry with error context on build/test failures
- **Session journaling** — full Markdown journal of every pipeline run for auditability

---

## Quick Start

```bash
# Clone
git clone https://github.com/shwe2498/autodev-agent.git
cd autodev-agent

# Setup
bash setup.sh
source .venv/bin/activate

# Configure
cp autodev.example.yaml autodev.yaml
# Edit autodev.yaml with your service URLs, tokens, etc.

# Run
autodev chat              # Interactive REPL
autodev develop PROJ-123  # Implement a ticket end-to-end
autodev review            # Review all open PRs
autodev status            # Morning brief
```

## Configuration

Copy `autodev.example.yaml` → `autodev.yaml` and configure:

| Section | What it configures |
|---------|-------------------|
| `llm` | Provider (OpenAI / Azure OpenAI / Anthropic), model, temperature |
| `issue_tracker` | Jira-compatible REST API (base URL, credentials, project key) |
| `git_host` | Bitbucket / GitHub / GitLab (base URL, fork/upstream, repo slug) |
| `ci` | Jenkins-compatible CI server (job name, platforms) |
| `workspace` | Project directory, journal path |
| `build` | Compile, test, and quality check commands |
| `watch` | Poll intervals for board watcher and approval poller |

Sensitive values (API keys, tokens) can also be set via environment variables — see `autodev.example.yaml` for details.

## Docker Deployment

```bash
# Build and run MCP server
docker compose up -d autodev-mcp

# With nginx TLS proxy (production)
docker compose --profile production up -d
```

## CLI Reference

```
autodev <command> [options]

Commands:
  develop <ticket>     Implement a ticket end-to-end
  revise  <ticket>     Revise PR based on review feedback
  review               Review all open PRs
  ship    <ticket>     Ship: commit, PR, CI, docs
  scan                 Quality gate (compile + test + lint)
  status               Morning brief
  next                 Suggest next action
  smart-ci             Run only affected tests
  create-test          AI-assisted test authoring
  run     <pipeline>   Run any pipeline by name
  chat                 Interactive REPL
  watch                Daemon: auto-dispatch from board
  journal              Show session journal

Options:
  --unattended    Skip confirmation prompts (CI/cron mode)
  --config PATH   Config file path (default: autodev.yaml)
  --verbose       Enable debug logging
```

## Tech Stack

- **Python 3.10+** with async-ready architecture
- **OpenAI / Azure OpenAI / Anthropic** — LLM function-calling (tool-use loop)
- **MCP Protocol** (2024-11-05) — JSON-RPC 2.0 over stdio and SSE
- **Rich** — TUI panels, progress bars, syntax-highlighted output
- **Docker + Nginx** — containerized deployment with TLS termination
- **prompt-toolkit** — interactive REPL with history and completion

## Project Structure

```
autodev/
├── __init__.py           # Version & metadata
├── cli.py                # CLI entry point (13 subcommands + REPL)
├── config.py             # YAML config loader, dataclass models
├── intent.py             # Natural language → pipeline routing
├── journal.py            # Markdown session journal
├── llm.py                # LLM engine with agentic tool-calling loop
├── mcp_server.py         # MCP protocol server (stdio + SSE)
├── orchestrator.py       # Pipeline definitions & execution engine
├── watcher.py            # Board watcher & approval poller
├── clients/
│   ├── ci_client.py          # CI server (Jenkins-compatible)
│   ├── git_host_client.py    # Git hosting (Bitbucket/GitHub/GitLab)
│   ├── issue_tracker_client.py  # Issue tracker (Jira-compatible)
│   └── wiki_client.py        # Wiki/docs (Confluence-compatible)
├── tools/
│   ├── files.py              # File read/write/edit/search
│   ├── shell.py              # Sandboxed shell execution
│   └── project_tools.py      # Import maps, test discovery, similarity
└── pipelines/                # (extensible pipeline modules)
```

## License

MIT

---

*Built by [Shweta Kirave](https://github.com/shwe2498) — demonstrating autonomous agent architecture for developer workflow automation.*
