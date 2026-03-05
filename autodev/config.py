"""Configuration management — loads autodev.yaml + env vars."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class LLMConfig:
    provider: str = "azure"                    # azure | openai | anthropic
    model: str = "gpt-4o"                       # deployment name for Azure, model name for OpenAI
    temperature: float = 0.2
    max_tokens: int = 4096
    # Azure OpenAI specific
    azure_endpoint: str = ""                     # e.g., https://<resource>.openai.azure.com/
    azure_api_version: str = "2025-01-01-preview"

    @property
    def api_key(self) -> str:
        key_map = {
            "openai": "OPENAI_API_KEY",
            "azure": "OPENAI_API_KEY",       # Azure uses same env var
            "anthropic": "ANTHROPIC_API_KEY",
        }
        env_var = key_map.get(self.provider, "OPENAI_API_KEY")
        val = os.environ.get(env_var, "")
        if not val:
            raise EnvironmentError(
                f"${env_var} is not set. Export it or add to ~/.autodev_env."
            )
        return val


@dataclass
class WorkspaceConfig:
    project_dir: str = os.environ.get("PROJECT_DIR", ".")
    journal_dir: str = ".autodev"
    reviews_dir: str = ".reviews"

    @property
    def journal_path(self) -> Path:
        return Path(self.project_dir) / self.journal_dir

    @property
    def reviews_path(self) -> Path:
        return Path(self.project_dir) / self.reviews_dir


@dataclass
class GitHostConfig:
    """Git hosting provider configuration (Bitbucket Server, GitHub, GitLab)."""
    provider: str = "bitbucket"               # bitbucket | github | gitlab
    base_url: str = ""                         # e.g., https://bitbucket.example.com
    upstream_project: str = ""                 # Upstream project key
    fork_project: str = ""                     # Fork project key
    repo_slug: str = ""                        # Repository slug

    @property
    def user(self) -> str:
        return os.environ.get("GIT_HOST_USER", "")

    @property
    def token(self) -> str:
        return os.environ.get("GIT_HOST_TOKEN", "")

    @property
    def upstream_api(self) -> str:
        return f"{self.base_url}/rest/api/1.0/projects/{self.upstream_project}/repos/{self.repo_slug}"

    @property
    def fork_api(self) -> str:
        return f"{self.base_url}/rest/api/1.0/projects/{self.fork_project}/repos/{self.repo_slug}"


@dataclass
class IssueTrackerConfig:
    """Issue tracker configuration (Jira Cloud, GitHub Issues, etc.)."""
    provider: str = "jira"                     # jira | github
    base_url: str = ""                         # e.g., https://myorg.atlassian.net
    project_key: str = ""                      # Jira project key or GitHub repo
    wiki_space: str = ""                       # Confluence space key (if using Jira+Confluence)

    @property
    def email(self) -> str:
        return os.environ.get("ISSUE_TRACKER_EMAIL", "")

    @property
    def api_token(self) -> str:
        return os.environ.get("ISSUE_TRACKER_TOKEN", "")


@dataclass
class GitConfig:
    username: str = ""
    display_name: str = ""
    branch_convention: str = "feature/{username}/{ticket}_{desc}"
    branch_max_length: int = 45


@dataclass
class BuildConfig:
    compile_cmd: str = "make build"
    clean_cmd: str = "make clean && make build"
    test_cmd: str = "make test"
    test_module: str = ""


@dataclass
class CIConfig:
    """CI server configuration (Jenkins, GitHub Actions, GitLab CI)."""
    provider: str = "jenkins"                  # jenkins | github_actions | gitlab_ci
    base_url: str = ""                         # Jenkins URL (if applicable)
    job_name: str = ""                         # Main build job
    test_job_name: str = ""                    # Test-specific job
    platforms: list[str] = field(default_factory=lambda: ["linux"])
    default_platform: str = "linux"
    verify_ssl: bool = True
    request_timeout: int = 30
    build_timeout: int = 3600
    poll_interval: int = 30

    @property
    def user(self) -> str:
        return os.environ.get("CI_USER", "")

    @property
    def api_token(self) -> str:
        return os.environ.get("CI_API_TOKEN", "")


@dataclass
class WikiConfig:
    """Wiki/documentation platform configuration."""
    parent_page_id: str = ""
    design_template: str = "Design: {ticket} — {summary}"
    report_label: str = "report"


@dataclass
class TestHistoryConfig:
    """Historical test results database (optional)."""
    host: str = ""
    port: int = 3306
    database: str = ""
    user: str = ""
    password: str = ""

    @property
    def db_host(self) -> str:
        return os.environ.get("TEST_DB_HOST", self.host)

    @property
    def db_user(self) -> str:
        return os.environ.get("TEST_DB_USER", self.user)

    @property
    def db_password(self) -> str:
        return os.environ.get("TEST_DB_PASSWORD", self.password)


@dataclass
class SelfCorrectionConfig:
    max_retries_attended: int = 2
    max_retries_unattended: int = 3
    retry_delay_seconds: int = 5


@dataclass
class WatchConfig:
    poll_interval: int = 120
    auto_start: bool = True
    jql_filter: str = 'assignee = currentUser() AND status = "In Progress" ORDER BY priority DESC'
    approval_timeout: int = 7200
    approval_poll_interval: int = 60


@dataclass
class AutoDevConfig:
    llm: LLMConfig = field(default_factory=LLMConfig)
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)
    git_host: GitHostConfig = field(default_factory=GitHostConfig)
    issue_tracker: IssueTrackerConfig = field(default_factory=IssueTrackerConfig)
    git: GitConfig = field(default_factory=GitConfig)
    build: BuildConfig = field(default_factory=BuildConfig)
    ci: CIConfig = field(default_factory=CIConfig)
    wiki: WikiConfig = field(default_factory=WikiConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)
    self_correction: SelfCorrectionConfig = field(default_factory=SelfCorrectionConfig)
    test_history: TestHistoryConfig = field(default_factory=TestHistoryConfig)


def _merge_dict(target: Any, source: dict) -> Any:
    """Recursively merge a dict into a dataclass."""
    if not isinstance(source, dict):
        return target
    for key, value in source.items():
        if hasattr(target, key):
            attr = getattr(target, key)
            if hasattr(attr, "__dataclass_fields__") and isinstance(value, dict):
                _merge_dict(attr, value)
            else:
                setattr(target, key, value)
    return target


def load_config(config_path: str | Path | None = None) -> AutoDevConfig:
    """Load configuration from YAML file, falling back to defaults.

    Search order:
    1. Explicit path (--config flag)
    2. $AUTODEV_CONFIG env var
    3. ./autodev.yaml (in working directory)
    4. ~/.autodev.yaml
    5. <package>/autodev.yaml (bundled default)
    """
    cfg = AutoDevConfig()

    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path))
    if env := os.environ.get("AUTODEV_CONFIG"):
        candidates.append(Path(env))
    candidates.append(Path.cwd() / "autodev.yaml")
    candidates.append(Path.home() / ".autodev.yaml")
    candidates.append(Path(__file__).parent.parent / "autodev.yaml")

    for path in candidates:
        if path.is_file():
            with open(path) as f:
                raw = yaml.safe_load(f) or {}
            _merge_dict(cfg, raw)
            break

    # Source credential env files
    autodev_env = Path.home() / ".autodev_env"
    if autodev_env.exists():
        _source_env_file(autodev_env)

    return cfg


def _source_env_file(path: Path) -> None:
    """Parse a simple KEY=VALUE env file and inject into os.environ."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:]
                if "=" in line:
                    key, _, value = line.partition("=")
                    key = key.strip()
                    value = value.strip().strip("'\"")
                    os.environ.setdefault(key, value)
    except OSError:
        pass
