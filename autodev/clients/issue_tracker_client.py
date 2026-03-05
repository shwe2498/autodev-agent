"""Issue tracker REST API client — supports Jira Cloud and similar platforms."""

from __future__ import annotations

import json
import logging
from typing import Any

import requests

from autodev.config import IssueTrackerConfig

log = logging.getLogger("autodev.clients.issue_tracker")


class IssueTrackerClient:
    """Lightweight REST client for issue tracking platforms (Jira, GitHub Issues, etc.)."""

    def __init__(self, cfg: IssueTrackerConfig):
        self.base_url = cfg.base_url.rstrip("/")
        self.email = cfg.email
        self.token = cfg.api_token
        self.project_key = cfg.project_key
        self._session = requests.Session()
        self._session.auth = (self.email, self.token)
        self._session.headers.update({"Content-Type": "application/json"})

    @property
    def api_root(self) -> str:
        return f"{self.base_url}/rest/api/3"

    def request(
        self,
        method: str,
        endpoint: str,
        body: str | None = None,
        query_params: str | None = None,
    ) -> str:
        """Generic REST request. Returns response as string."""
        url = f"{self.api_root}/{endpoint.lstrip('/')}"
        if query_params:
            url = f"{url}?{query_params}"

        log.info("IssueTracker %s %s", method, url)

        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                data=body if body else None,
                timeout=30,
            )
            if resp.status_code >= 400:
                return f"[error] {method} {endpoint} → HTTP {resp.status_code}: {resp.text[:500]}"
            return resp.text
        except requests.RequestException as exc:
            return f"[error] Request failed: {exc}"

    def verify(self) -> tuple[bool, str]:
        """Verify connectivity. Returns (ok, message)."""
        result = self.request("GET", "myself")
        if result.startswith("[error]"):
            return False, result
        try:
            data = json.loads(result)
            return True, f"Issue tracker OK — logged in as {data.get('displayName', 'unknown')}"
        except json.JSONDecodeError:
            return False, f"Non-JSON response: {result[:200]}"

    def fetch_ticket(self, ticket_key: str) -> dict[str, Any] | str:
        """Fetch a ticket with common fields."""
        fields = "summary,status,issuetype,priority,description,comment,labels,components,issuelinks"
        result = self.request("GET", f"issue/{ticket_key}", query_params=f"fields={fields}")
        if result.startswith("[error]"):
            return result
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return f"[error] Cannot parse response: {result[:200]}"

    def add_comment(self, ticket_key: str, comment: str) -> str:
        """Add a comment to a ticket."""
        body = json.dumps({
            "body": {
                "type": "doc",
                "version": 1,
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": comment}]}],
            }
        })
        return self.request("POST", f"issue/{ticket_key}/comment", body=body)

    def transition(self, ticket_key: str, status: str) -> str:
        """Transition a ticket to a new status."""
        # First get available transitions
        result = self.request("GET", f"issue/{ticket_key}/transitions")
        if result.startswith("[error]"):
            return result
        try:
            data = json.loads(result)
            transitions = data.get("transitions", [])
            target = next(
                (t for t in transitions if t["name"].lower() == status.lower()),
                None,
            )
            if not target:
                available = [t["name"] for t in transitions]
                return f"[error] Status '{status}' not available. Available: {available}"
            body = json.dumps({"transition": {"id": target["id"]}})
            return self.request("POST", f"issue/{ticket_key}/transitions", body=body)
        except (json.JSONDecodeError, KeyError) as exc:
            return f"[error] Transition failed: {exc}"
