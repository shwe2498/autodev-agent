"""Project analysis tools — import-chain analysis, test discovery, and similarity.

These tools give the LLM semantic understanding of which tests are affected
by code changes, their historical patterns, and structural similarity for
test-suite authoring.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger("autodev.tools.project")

# ── Patterns ─────────────────────────────────────────────────────────
# Match Java import statements to extract packages
_IMPORT_RE = re.compile(r"^import\s+([a-zA-Z_][a-zA-Z0-9_.]*)\.[A-Z].*;", re.MULTILINE)

# File type categories
_TEST_CODE_EXTS = {".java", ".py", ".groovy", ".kt", ".ts", ".js"}
_CONFIG_EXTS = {".properties", ".xml", ".yaml", ".yml", ".json", ".cfg"}


# =====================================================================
# Import Mapper — maps source packages to test suites via imports
# =====================================================================

class ImportMapper:
    """Maps source packages to test suites via import analysis.

    Scans test source directories for import statements, builds forward
    (suite → packages) and reverse (package → suites) maps.
    Cached to disk as JSON for sub-second reloads.
    """

    def __init__(self, project_dir: str, cache_path: str | None = None):
        self.project_dir = Path(project_dir)
        self.cache_path = Path(cache_path) if cache_path else (
            self.project_dir / ".autodev" / "import_map.json"
        )
        self.forward_map: dict[str, set[str]] = {}   # suite → {package, ...}
        self.reverse_map: dict[str, set[str]] = {}   # package → {suite, ...}
        self._loaded = False

    def load_or_build(self) -> None:
        """Load from cache or scan the workspace."""
        if self._loaded:
            return
        if self.cache_path.exists():
            self._load_cache()
        else:
            self._scan()
            self._save_cache()
        self._loaded = True

    def _scan(self) -> None:
        """Scan test source files for import statements."""
        test_dirs = list(self.project_dir.glob("**/src/test/**/*.java"))
        test_dirs += list(self.project_dir.glob("**/src/test/**/*.py"))

        for path in test_dirs:
            suite_name = path.stem
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            packages = set(_IMPORT_RE.findall(content))
            if packages:
                self.forward_map[suite_name] = packages
                for pkg in packages:
                    self.reverse_map.setdefault(pkg, set()).add(suite_name)

        log.info(
            "Import map built: %d suites, %d packages",
            len(self.forward_map),
            len(self.reverse_map),
        )

    def _load_cache(self) -> None:
        """Load from JSON cache."""
        try:
            data = json.loads(self.cache_path.read_text())
            self.forward_map = {k: set(v) for k, v in data.get("forward", {}).items()}
            self.reverse_map = {k: set(v) for k, v in data.get("reverse", {}).items()}
            self._loaded = True
            log.info("Loaded import map from cache: %s", self.cache_path)
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Cache load failed, rescanning: %s", exc)
            self._scan()
            self._save_cache()

    def _save_cache(self) -> None:
        """Save to JSON cache."""
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "forward": {k: sorted(v) for k, v in self.forward_map.items()},
            "reverse": {k: sorted(v) for k, v in self.reverse_map.items()},
        }
        self.cache_path.write_text(json.dumps(data, indent=2))

    def get_affected_suites(self, packages: list[str]) -> list[str]:
        """Given changed packages, return affected test suites."""
        self.load_or_build()
        affected: set[str] = set()
        for pkg in packages:
            # Match exact and prefix
            for mapped_pkg, suites in self.reverse_map.items():
                if mapped_pkg == pkg or mapped_pkg.startswith(pkg + "."):
                    affected.update(suites)
        return sorted(affected)

    def find_similar(self, suite_name: str, top_n: int = 10) -> list[tuple[str, float]]:
        """Find suites with similar import profiles (Jaccard similarity)."""
        self.load_or_build()
        if suite_name not in self.forward_map:
            return []

        target_pkgs = self.forward_map[suite_name]
        scores: list[tuple[str, float]] = []

        for name, pkgs in self.forward_map.items():
            if name == suite_name:
                continue
            intersection = len(target_pkgs & pkgs)
            union = len(target_pkgs | pkgs)
            if union > 0:
                scores.append((name, intersection / union))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_n]


# ── Global mapper instance ───────────────────────────────────────────
_mapper: ImportMapper | None = None


def _get_mapper(project_dir: str) -> ImportMapper:
    global _mapper
    if _mapper is None or str(_mapper.project_dir) != project_dir:
        _mapper = ImportMapper(project_dir)
    return _mapper


# =====================================================================
# Tool functions — called by the LLM via function-calling
# =====================================================================

def list_test_suites(
    pattern: str = "",
    project_dir: str = ".",
) -> str:
    """List test suites in the project, optionally filtered."""
    mapper = _get_mapper(project_dir)
    mapper.load_or_build()

    suites = sorted(mapper.forward_map.keys())
    if pattern:
        regex = re.compile(pattern, re.IGNORECASE)
        suites = [s for s in suites if regex.search(s)]

    if not suites:
        return "[no test suites found]"

    lines = [f"Found {len(suites)} test suites:"]
    for s in suites[:100]:
        pkg_count = len(mapper.forward_map.get(s, set()))
        lines.append(f"  {s} ({pkg_count} imports)")

    if len(suites) > 100:
        lines.append(f"  ... and {len(suites) - 100} more")

    return "\n".join(lines)


def find_similar_code(
    query: str,
    project_dir: str = ".",
    max_results: int = 10,
) -> str:
    """Find test suites or code similar to the given query."""
    mapper = _get_mapper(project_dir)
    results = mapper.find_similar(query, top_n=max_results)

    if not results:
        return f"[no similar suites found for '{query}']"

    lines = [f"Top {len(results)} similar suites to '{query}':"]
    for name, score in results:
        lines.append(f"  {name} (similarity: {score:.2%})")

    return "\n".join(lines)


def get_affected_tests(
    packages: list[str],
    project_dir: str = ".",
) -> str:
    """Given changed source packages, return which test suites are affected."""
    mapper = _get_mapper(project_dir)
    affected = mapper.get_affected_suites(packages)

    if not affected:
        return f"[no test suites affected by: {', '.join(packages)}]"

    lines = [f"Affected test suites ({len(affected)}):"]
    for s in affected:
        lines.append(f"  {s}")

    return "\n".join(lines)


def get_import_map_summary(project_dir: str = ".") -> str:
    """Get a summary of the import map: suites, packages, coverage stats."""
    mapper = _get_mapper(project_dir)
    mapper.load_or_build()

    total_suites = len(mapper.forward_map)
    total_packages = len(mapper.reverse_map)
    avg_imports = (
        sum(len(v) for v in mapper.forward_map.values()) / total_suites
        if total_suites > 0
        else 0
    )

    return (
        f"Import Map Summary:\n"
        f"  Total test suites: {total_suites}\n"
        f"  Total source packages: {total_packages}\n"
        f"  Avg imports per suite: {avg_imports:.1f}\n"
    )
