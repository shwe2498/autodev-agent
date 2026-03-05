"""CI server REST API client — supports Jenkins, GitHub Actions, etc."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import requests

from autodev.config import CIConfig

log = logging.getLogger("autodev.clients.ci")


class CIClient:
    """Lightweight REST client for CI servers (Jenkins, etc.)."""

    def __init__(self, cfg: CIConfig):
        self.cfg = cfg
        self._session = requests.Session()
        self._session.auth = (cfg.user, cfg.api_token)
        self._session.headers.update({"Content-Type": "application/json"})
        self._session.verify = cfg.verify_ssl

    @property
    def base_url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        body: str | None = None,
        query_params: str | None = None,
    ) -> str:
        """Generic CI REST request."""
        url = f"{self.base_url}/{path.lstrip('/')}"
        if query_params:
            url = f"{url}?{query_params}"

        log.info("CI %s %s", method, url)

        try:
            resp = self._session.request(
                method=method.upper(),
                url=url,
                data=body if body else None,
                timeout=self.cfg.request_timeout,
            )
            if resp.status_code >= 400:
                return (
                    f"[error] CI {method} {path} → "
                    f"HTTP {resp.status_code}: {resp.text[:500]}"
                )
            if resp.status_code == 201:
                location = resp.headers.get("Location", "")
                return json.dumps({"status": "queued", "location": location})
            return resp.text if resp.text else '{"status": "ok"}'
        except requests.RequestException as exc:
            return f"[error] CI request failed: {exc}"

    def verify(self) -> tuple[bool, str]:
        """Verify connectivity to CI server."""
        result = self.request("GET", "api/json", query_params="tree=nodeName,url")
        if result.startswith("[error]"):
            return False, result
        try:
            data = json.loads(result)
            return True, f"CI OK — {data.get('nodeName', 'connected')}"
        except json.JSONDecodeError:
            return False, f"Non-JSON response: {result[:200]}"

    def trigger_build(
        self,
        job_name: str | None = None,
        parameters: dict[str, str] | None = None,
        branch: str | None = None,
        platform: str | None = None,
    ) -> str:
        """Trigger a CI build."""
        job = job_name or self.cfg.job_name
        if not job:
            return '[error] No CI job configured. Set ci.job_name in autodev.yaml'

        params = parameters or {}
        if branch:
            params["BRANCH"] = branch
        if platform:
            params["PLATFORM"] = platform

        if params:
            param_str = "&".join(f"{k}={requests.utils.quote(str(v))}" for k, v in params.items())
            return self.request("POST", f"job/{job}/buildWithParameters", query_params=param_str)
        else:
            return self.request("POST", f"job/{job}/build")

    def trigger_all_platforms(
        self,
        branch: str,
        job_name: str | None = None,
        extra_params: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Trigger builds for all configured platforms."""
        results: dict[str, str] = {}
        for plat in self.cfg.platforms:
            params = dict(extra_params or {})
            log.info("Triggering %s build for branch %s", plat, branch)
            result = self.trigger_build(
                job_name=job_name,
                parameters=params,
                branch=branch,
                platform=plat,
            )
            results[plat] = result
        return results

    def get_build_status(self, build_url: str) -> dict[str, Any]:
        """Get build status from a build URL."""
        result = self.request("GET", f"{build_url}api/json")
        if result.startswith("[error]"):
            return {"error": result}
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return {"error": f"Cannot parse: {result[:200]}"}

    def get_console_output(self, job_name: str | None = None, build_number: str = "lastBuild") -> str:
        """Get console output for a build."""
        job = job_name or self.cfg.job_name
        return self.request("GET", f"job/{job}/{build_number}/consoleText")
