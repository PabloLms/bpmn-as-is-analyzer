from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml


Analyzer = Callable[[Path], Any]


class AnalyzerRegistry:
    """Runtime registry for implemented analyzers and declared future capabilities."""

    def __init__(self, catalog_path: Path):
        data = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
        self._capabilities: dict[str, str] = dict(data.get("analyzers", {}))
        self._analyzers: dict[str, Analyzer] = {}

    def register(self, capability: str, analyzer: Analyzer, status: str = "PARTIAL") -> None:
        if not capability.strip():
            raise ValueError("Capability name cannot be empty")
        if status not in {"IMPLEMENTED", "PARTIAL"}:
            raise ValueError("Only working analyzers can be registered")
        self._capabilities[capability] = status
        self._analyzers[capability] = analyzer

    @property
    def capabilities(self) -> dict[str, str]:
        return dict(self._capabilities)

    def analyze(self, target: Path, selected: list[str] | None = None) -> dict:
        names = selected if selected is not None else sorted(self._analyzers)
        results = {}
        for name in names:
            if name not in self._analyzers:
                status = self._capabilities.get(name, "UNKNOWN")
                raise ValueError(f"No analyzer is registered for {name!r} (status: {status})")
            results[name] = self._analyzers[name](target)
        return {"capabilities": self.capabilities, "results": results}