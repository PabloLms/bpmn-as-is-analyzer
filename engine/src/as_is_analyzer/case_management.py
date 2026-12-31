from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from as_is_analyzer.locations import cases_dir
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CaseMode(StrEnum):
    HAR_AND_DYNATRACE = "HAR_AND_DYNATRACE"
    DYNATRACE_ONLY = "DYNATRACE_ONLY"
    ENDPOINT_ONLY = "ENDPOINT_ONLY"


class CaseInput(BaseModel):
    kind: str
    path: Path
    sha256: str
    size_bytes: int


class CaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: CaseMode
    har_path: Path | None = None
    dynatrace_paths: list[Path] = Field(default_factory=list)
    endpoint: str | None = None
    http_method: str = "GET"
    repository_path: Path | None = None
    service_ids: list[str] = Field(default_factory=list)
    environment: str | None = None

    @model_validator(mode="after")
    def validate_inputs(self) -> CaseRequest:
        if self.mode is CaseMode.HAR_AND_DYNATRACE:
            if self.har_path is None or not self.dynatrace_paths:
                raise ValueError("HAR_AND_DYNATRACE requires one HAR file and at least one Dynatrace file")
        elif self.mode is CaseMode.DYNATRACE_ONLY and not self.dynatrace_paths:
            raise ValueError("DYNATRACE_ONLY requires at least one Dynatrace CSV/JSON file")
        elif self.mode is CaseMode.ENDPOINT_ONLY and not self.endpoint:
            raise ValueError("ENDPOINT_ONLY requires an endpoint URL")

        if self.har_path is not None:
            self.har_path = self.har_path.expanduser().resolve()
            if not self.har_path.is_file() or self.har_path.suffix.casefold() not in {".har", ".json"}:
                raise ValueError("HAR input must be an existing .har or .json file")
        normalized_dynatrace = []
        for path in self.dynatrace_paths:
            resolved = path.expanduser().resolve()
            if not resolved.is_file() or resolved.suffix.casefold() not in {".csv", ".json"}:
                raise ValueError(f"Dynatrace input must be an existing CSV/JSON file: {resolved}")
            normalized_dynatrace.append(resolved)
        if len(set(normalized_dynatrace)) != len(normalized_dynatrace):
            raise ValueError("The same Dynatrace file was selected more than once")
        self.dynatrace_paths = normalized_dynatrace

        if self.repository_path is not None:
            self.repository_path = self.repository_path.expanduser().resolve()
            if not self.repository_path.is_dir():
                raise ValueError("Repository path must point to an existing directory")
        if self.mode is CaseMode.ENDPOINT_ONLY and self.repository_path is None and not self.service_ids:
            raise ValueError("ENDPOINT_ONLY requires a selected service or local repository path")
        if self.endpoint:
            self.endpoint = self.endpoint.strip()
        self.service_ids = list(dict.fromkeys(item.strip() for item in self.service_ids if item.strip()))
        if self.environment is not None:
            self.environment = self.environment.strip() or None
        self.http_method = self.http_method.strip().upper()
        return self


class CaseManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    mode: CaseMode
    created_at: datetime
    input_files: list[CaseInput] = Field(default_factory=list)
    endpoint: str | None = None
    http_method: str | None = None
    repository_path: Path | None = None
    service_ids: list[str] = Field(default_factory=list)
    environment: str | None = None
    microservice_catalog_sha256: str | None = None
    environment_profiles: dict[str, list[str]] = Field(default_factory=dict)
    configuration_sources: list[dict[str, str | bool | None]] = Field(default_factory=list)
    source_code_available: bool = False
    state: str = "CREATED"
    artifacts: dict[str, str] = Field(default_factory=dict)
    summary: dict[str, int | str | bool] = Field(default_factory=dict)


def _file_reference(path: Path, kind: str) -> CaseInput:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return CaseInput(kind=kind, path=path, sha256=digest.hexdigest(), size_bytes=path.stat().st_size)


def create_case(request: CaseRequest, work_root: Path | None = None) -> tuple[CaseManifest, Path]:
    """Create a case manifest; original HAR, telemetry, and source files remain in place."""
    work_root = work_root or cases_dir()
    inputs = []
    if request.har_path is not None:
        inputs.append(_file_reference(request.har_path, "har"))
    inputs.extend(_file_reference(path, "dynatrace") for path in request.dynatrace_paths)
    now = datetime.now(timezone.utc)
    case_id = f"case-{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    manifest = CaseManifest(
        case_id=case_id,
        mode=request.mode,
        created_at=now,
        input_files=inputs,
        endpoint=request.endpoint,
        http_method=request.http_method if request.mode is CaseMode.ENDPOINT_ONLY else None,
        repository_path=request.repository_path,
        service_ids=request.service_ids,
        environment=request.environment,
        source_code_available=request.repository_path is not None,
    )
    case_dir = work_root / case_id
    case_dir.mkdir(parents=True, exist_ok=False)
    (case_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return manifest, case_dir


def load_case_manifest(path: Path) -> CaseManifest:
    return CaseManifest.model_validate_json(path.read_text(encoding="utf-8"))
