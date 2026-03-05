"""Wiki/Documentation platform REST API client — supports Confluence, etc."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import requests

from autodev.config import IssueTrackerConfig

log = logging.getLogger("autodev.clients.wiki")


class WikiClient:
    """REST client for wiki/documentation platforms (Confluence Cloud, etc.)."""

    def __init__(self, cfg: IssueTrackerConfig):
        self.base_url = cfg.base_url.rstrip("/")
        self.space_key = getattr(cfg, "wiki_space", "")
        self._session = requests.Session()
        self._session.auth = (cfg.email, cfg.api_token)
        self._session.headers.update({"Content-Type": "application/json"})

    @property
    def api_root(self) -> str:
        return f"{self.base_url}/wiki/rest/api"

    def request(
        self,
        method: str,
        endpoint: str,
        body: str | None = None,
        query_params: str | None = None,
    ) -> str:
        """Generic wiki REST request."""
        url = f"{self.api_root}/{endpoint.lstrip('/')}"
        if query_params:
            url = f"{url}?{query_params}"

        log.info("Wiki %s %s", method, url)

        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                data=body if body else None,
                timeout=30,
            )
            if resp.status_code >= 400:
                return (
                    f"[error] Wiki {method} {endpoint} → "
                    f"HTTP {resp.status_code}: {resp.text[:500]}"
                )
            return resp.text
        except requests.RequestException as exc:
            return f"[error] Wiki request failed: {exc}"

    def verify(self) -> tuple[bool, str]:
        """Verify connectivity."""
        if not self.space_key:
            return False, "Wiki space key not configured"
        result = self.request("GET", f"space/{self.space_key}")
        if result.startswith("[error]"):
            return False, result
        try:
            data = json.loads(result)
            return True, f"Wiki OK — space: {data.get('name', self.space_key)}"
        except json.JSONDecodeError:
            return False, f"Non-JSON response: {result[:200]}"

    def search_by_ticket(self, ticket_key: str, max_results: int = 10) -> list[dict[str, Any]]:
        """Search for pages mentioning a ticket key."""
        cql = (
            f'space="{self.space_key}" AND '
            f'(text~"{ticket_key}" OR title~"{ticket_key}" OR label="{ticket_key.lower()}")'
        )
        params = f"cql={requests.utils.quote(cql)}&limit={max_results}"
        result = self.request("GET", "content/search", query_params=params)
        if result.startswith("[error]"):
            return []
        try:
            data = json.loads(result)
            return data.get("results", [])
        except json.JSONDecodeError:
            return []

    def get_page(self, page_id: str, expand: str = "body.storage,version") -> dict[str, Any] | str:
        """Fetch a page by ID."""
        result = self.request("GET", f"content/{page_id}", query_params=f"expand={expand}")
        if result.startswith("[error]"):
            return result
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return f"[error] Cannot parse page: {result[:200]}"

    def create_page(
        self,
        title: str,
        body_html: str,
        parent_id: str = "",
        labels: list[str] | None = None,
    ) -> str:
        """Create a new wiki page."""
        page = {
            "type": "page",
            "title": title,
            "space": {"key": self.space_key},
            "body": {"storage": {"value": body_html, "representation": "storage"}},
        }
        if parent_id:
            page["ancestors"] = [{"id": parent_id}]
        result = self.request("POST", "content", body=json.dumps(page))
        if result.startswith("[error]"):
            return result
        try:
            data = json.loads(result)
            page_id = data.get("id", "?")
            if labels:
                label_body = json.dumps([{"prefix": "global", "name": l} for l in labels])
                self.request("POST", f"content/{page_id}/label", body=label_body)
            return json.dumps({"id": page_id, "title": title, "status": "created"})
        except json.JSONDecodeError:
            return result
