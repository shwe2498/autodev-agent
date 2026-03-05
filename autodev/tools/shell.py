"""Shell tool — executes commands in the project workspace."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("autodev.tools.shell")


def run_shell(
    command: str,
    cwd: str | None = None,
    timeout: int = 300,
    *,
    default_cwd: str = os.environ.get("PROJECT_DIR", "."),
) -> str:
    """Run a shell command and return combined output.

    Returns a structured string: exit_code, stdout, stderr.
    """
    work_dir = cwd or default_cwd
    log.info("$ %s  (cwd=%s, timeout=%ds)", command, work_dir, timeout)

    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_build_env(),
        )
        output_parts = []
        if result.stdout:
            output_parts.append(result.stdout)
        if result.stderr:
            output_parts.append(f"[stderr]\n{result.stderr}")
        output_parts.append(f"[exit_code: {result.returncode}]")
        return "\n".join(output_parts)
    except subprocess.TimeoutExpired:
        return f"[error] Command timed out after {timeout}s: {command}"
    except OSError as e:
        return f"[error] Failed to execute: {e}"


def _build_env() -> dict[str, str]:
    """Build environment with sourced credentials."""
    env = os.environ.copy()
    # Source additional env files if they exist
    env_file = Path.home() / ".autodev_env"
    if env_file.exists():
        try:
            with open(env_file) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("export "):
                        line = line[7:]
                    if "=" in line:
                        key, _, value = line.partition("=")
                        env.setdefault(key.strip(), value.strip().strip("'\""))
        except OSError:
            pass
    return env
