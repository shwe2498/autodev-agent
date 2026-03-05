"""Git hosting REST API client — supports Bitbucket Server, GitHub, GitLab."""

from __future__ import annotations

import json
import logging
from typing import Any

import requests

from autodev.config import GitHostConfig

log = logging.getLogger("autodev.clients.git_host")


class GitHostClient:
    """Lightweight REST client for git hosting platforms."""

    def __init__(self, cfg: GitHostConfig):
        self.cfg = cfg
        self._session = requests.Session()
        self._session.auth = (cfg.user, cfg.token)
        self._session.headers.update({"Content-Type": "application/json"})

    @property
    def api_root(self) -> str:
        return f"{self.cfg.base_url}/rest/api/1.0"

    def request(
        self,
        method: str,
        endpoint: str,
        body: str | None = None,
    ) -> str:
        """Generic REST request. Returns response as string."""
        url = f"{self.api_root}/{endpoint.lstrip('/')}"
        log.info("GitHost %s %s", method, url)

        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                data=body if body else None,
                timeout=30,
            )
            if resp.status_code >= 400:
                return (
                    f"[error] {method} {endpoint} → "
                    f"HTTP {resp.status_code}: {resp.text[:500]}"
                )
            return resp.text
        except requests.RequestException as exc:
            return f"[error] Request failed: {exc}"

    def verify(self) -> tuple[bool, str]:
        """Verify connectivity."""
        endpoint = f"projects/{self.cfg.upstream_project}/repos/{self.cfg.repo_slug}"
        result = self.request("GET", endpoint)
        if result.startswith("[error]"):
            return False, result
        try:
            data = json.loads(result)
            return True, f"Git host OK — repo: {data.get('slug', '?')}"
        except json.JSONDecodeError:
            return False, f"Non-JSON response: {result[:200]}"

    def list_prs(
        self,
        project: str | None = None,
        role: str = "REVIEWER",
        state: str = "OPEN",
    ) -> list[dict[str, Any]]:
        """List pull requests where user has the given role."""
        proj = project or self.cfg.upstream_project
        endpoint = (
            f"projects/{proj}/repos/{self.cfg.repo_slug}/pull-requests"
            f"?state={state}&role={role}&limit=50"
        )
        result = self.request("GET", endpoint)
        if result.startswith("[error]"):
            log.error("Failed to list PRs: %s", result)
            return []
        try:
            data = json.loads(result)
            return data.get("values", [])
        except json.JSONDecodeError:
            return []

    def get_pr_diff(self, pr_id: int, project: str | None = None) -> str:
        """Fetch the diff for a pull request."""
        proj = project or self.cfg.upstream_project
        endpoint = f"projects/{proj}/repos/{self.cfg.repo_slug}/pull-requests/{pr_id}/diff"
        return self.request("GET", endpoint)

    def create_pr(
        self,
        title: str,
        description: str,
        from_branch: str,
        to_branch: str = "master",
    ) -> str:
        """Create a pull request from fork to upstream."""
        body = json.dumps({
            "title": title,
            "description": description,
            "state": "OPEN",
            "open": True,
            "closed": False,
            "fromRef": {
                "id": f"refs/heads/{from_branch}",
                "repository": {
                    "slug": self.cfg.repo_slug,
                    "project": {"key": self.cfg.fork_project},
                },
            },
            "toRef": {
                "id": f"refs/heads/{to_branch}",
                "repository": {
                    "slug": self.cfg.repo_slug,
                    "project": {"key": self.cfg.upstream_project},
                },
            },
        })
        endpoint = (
            f"projects/{self.cfg.upstream_project}/repos/{self.cfg.repo_slug}/pull-requests"
        )
        return self.request("POST", endpoint, body=body)

    def get_pr(self, pr_id: int, project: str | None = None) -> str:
        """Get PR details."""
        proj = project or self.cfg.upstream_project
        endpoint = f"projects/{proj}/repos/{self.cfg.repo_slug}/pull-requests/{pr_id}"
        return self.request("GET", endpoint)
