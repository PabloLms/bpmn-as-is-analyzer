from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import time
import platform
from pathlib import Path
from typing import Any

import yaml
from toon_format import decode as decode_toon, encode as encode_toon

if __package__:
    from .cgr_cache import CachedIndex, EXCLUDED_NAMES, EXCLUDED_PATTERNS, SourceChangedError, ignored_replica_names, index_lock, obtain_index, source_fingerprint
    from .locations import catalog_file
    from .cgr_paths import graph_root, graph_workspace
else:
    from cgr_cache import CachedIndex, EXCLUDED_NAMES, EXCLUDED_PATTERNS, SourceChangedError, ignored_replica_names, index_lock, obtain_index, source_fingerprint
    from locations import catalog_file
    from cgr_paths import graph_root, graph_workspace


REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CATALOG = catalog_file()
WORK_ROOT = graph_root()
PROGRESS_PREFIX = "AS_IS_CGR_EVENT "
GRAPH_DEPTH = 4
JAVA_FRONTENDS = {"heuristic", "javac"}


def _emit_progress(event: str, **fields: Any) -> None:
    print(PROGRESS_PREFIX + json.dumps({"event": event, **fields}, ensure_ascii=True), flush=True)


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")[:48]


def _load_evidence(case_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = json.loads((case_dir / "manifest.json").read_text(encoding="utf-8"))
    evidence_name = manifest.get("artifacts", {}).get("evidence")
    if not evidence_name:
        raise ValueError("manifest.json does not identify an evidence artifact")
    evidence_path = case_dir / evidence_name
    text = evidence_path.read_text(encoding="utf-8")
    evidence = decode_toon(text) if evidence_path.suffix.casefold() == ".toon" else json.loads(text)
    if evidence.get("case", {}).get("case_id") != manifest.get("case_id"):
        raise ValueError("manifest and evidence belong to different cases")
    return manifest, evidence


def _load_services(catalog_path: Path) -> dict[str, dict[str, Any]]:
    catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    services = {}
    for item in catalog.get("services", []):
        repository = Path(item["repository_path"]).expanduser()
        resolved = repository if repository.is_absolute() else catalog_path.parent / repository
        services[item["service_id"]] = {**item, "repository_path": str(resolved.resolve())}
    return services


def build_graph_context(report: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    if report.get("case_id") != manifest.get("case_id"):
        raise ValueError("Graph report belongs to a different case")
    if report.get("environment") != manifest.get("environment"):
        raise ValueError("Graph report belongs to a different environment")
    if report.get("mode") != "READ_ONLY_STATIC_CODE_GRAPH":
        raise ValueError("Graph report is not a read-only static analysis")
    java_frontend = report.get("java_frontend", "heuristic")
    if java_frontend not in JAVA_FRONTENDS:
        raise ValueError("Graph report has an unsupported Java frontend")
    selected_services = set(manifest.get("service_ids", []))
    projects = []
    for project in report.get("projects", []):
        service_id = project.get("service_id")
        if service_id not in selected_services:
            raise ValueError("Graph report contains a service not selected in the case")
        queries = []
        for query in project.get("queries", []):
            queries.append({
                "qualified_class": query.get("qualified_class"),
                "method_name": query.get("method_name"),
                "source_path": query.get("source_path"),
                "source_line": query.get("source_line"),
                "resolution_status": query.get("resolution_status"),
                "callees_status": (
                    "AVAILABLE" if query.get("callees_exit_code") == 0 and query.get("callees_output_status") == "PARSED"
                    else "UNVERIFIED" if query.get("callees_exit_code") == 0 and not query.get("callees_output_status")
                    else "UNKNOWN"
                ),
                "callees": [
                    {
                        "qualified_name": callee.get("qualified_name"),
                        "depth": callee.get("depth"),
                        "resolution": callee.get("resolution"),
                    }
                    for callee in query.get("callees", [])
                ] if query.get("callees_exit_code") == 0 else [],
            })
        projects.append({
            "service_id": service_id,
            "analysis_status": "PARTIAL" if project.get("index_exit_code") == 0 else "FAILED",
            "failure": project.get("failure") if project.get("failure") in {"REPLICA_FAILED", "CATALOG_NOT_FOUND", "INDEX_FAILED", "SOURCE_CHANGED", "QUERY_FAILED"} else None,
            "index_status": project.get("index_status") if project.get("index_status") in {"BUILT", "REUSED"} else None,
            "index_cache_key": project.get("index_cache_key") if re.fullmatch(r"[0-9a-f]{64}", str(project.get("index_cache_key") or "")) else None,
            "source_fingerprint": project.get("source_fingerprint") if re.fullmatch(r"[0-9a-f]{64}", str(project.get("source_fingerprint") or "")) else None,
            "case_source_status": project.get("case_source_status") if project.get("case_source_status") in {"MATCH", "UNVERIFIED", "MISMATCH"} else "UNVERIFIED",
            "queries": queries,
        })
    return {
        "case_id": report["case_id"],
        "environment": report.get("environment"),
        "engine": "code-graph-rag",
        "analysis_kind": "STATIC_POSSIBLE_CALLS",
        "runtime_execution_proven": False,
        "source_revision_status": "UNVERIFIED",
        "java_frontend": java_frontend,
        "query_depth": report.get("query_depth") if type(report.get("query_depth")) is int else None,
        "projects": projects,
    }


def export_graph_context(case_dir: Path, report_path: Path) -> Path:
    manifest, evidence = _load_evidence(case_dir)
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    context = build_graph_context(report, manifest)
    evidence_path = case_dir / manifest["artifacts"]["evidence"]
    context["evidence_sha256"] = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    report_evidence_hash = report.get("evidence_sha256")
    if report_evidence_hash and report_evidence_hash != context["evidence_sha256"]:
        raise ValueError("Graph report was generated from different evidence")
    context["report_evidence_status"] = "MATCH" if report_evidence_hash else "UNVERIFIED"
    context["report_sha256"] = hashlib.sha256(report_bytes).hexdigest()
    observed_routes = {
        (item.get("service_id"), item.get("qualified_class"), item.get("method_name"),
         item.get("source"), item.get("line"))
        for item in evidence.get("route_matches", [])
    }
    observed_contracts = {
        (item.get("source_service_id"), item.get("source_interface"), item.get("client_method"),
         item.get("client_method_source"), item.get("client_method_line"))
        for item in evidence.get("feign_exchanges", [])
        if item.get("contract_status") == "CODE_CONFIRMED"
    }
    for project in context["projects"]:
        for query in project["queries"]:
            anchor = (project["service_id"], query["qualified_class"], query["method_name"],
                      query["source_path"], query["source_line"])
            query["anchor_status"] = (
                "EVIDENCE_MATCH" if all(value is not None and value != "" for value in anchor)
                and anchor in observed_routes | observed_contracts else "UNVERIFIED"
            )
    output = case_dir / "graph-context.toon"
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encode_toon(context) + "\n")
    return output


def _mirror_repository(service_id: str, service: dict[str, Any], workspace: Path) -> Path:
    repository = Path(service["repository_path"])
    if not repository.is_dir():
        raise FileNotFoundError(f"Repository does not exist for {service_id}: {repository}")
    service_key = hashlib.sha256(service_id.encode("utf-8")).hexdigest()[:12]
    mirror = workspace / "r" / service_key
    if mirror.exists():
        raise FileExistsError(f"Replica already exists; choose a fresh CGR_WORK_ROOT: {mirror}")

    shutil.copytree(
        repository,
        mirror,
        dirs_exist_ok=False,
        ignore=ignored_replica_names,
    )
    return mirror


def _cgr_executable() -> str | None:
    local = REPO_ROOT / ".venv-cgr" / ("Scripts/cgr.exe" if os.name == "nt" else "bin/cgr")
    if os.name != "nt" and not local.is_file():
        local = REPO_ROOT / ".venv-cgr-linux/bin/cgr"
    return str(local) if local.is_file() else shutil.which("cgr")


def _run_cgr(arguments: list[str], environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    executable = environment.get("CGR_EXECUTABLE") or _cgr_executable()
    if not executable:
        raise RuntimeError("cgr executable not found in its isolated environment")
    return subprocess.run(
        [executable, *arguments],
        cwd=Path(environment["CGR_HOME"]),
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def _index_signature(java_frontend: str = "heuristic") -> str:
    if java_frontend not in JAVA_FRONTENDS:
        raise ValueError("java_frontend must be heuristic or javac")
    required = ("code-graph-rag", "tree-sitter", "tree-sitter-java", "cgr-graph-rs")
    optional = (
        "tree-sitter-python", "tree-sitter-javascript", "tree-sitter-typescript", "tree-sitter-rust",
        "tree-sitter-go", "tree-sitter-scala", "tree-sitter-c", "tree-sitter-cpp", "tree-sitter-lua",
        "tree-sitter-julia", "tree-sitter-php", "tree-sitter-c-sharp", "tree-sitter-dart",
        "tree-sitter-sql", "tree-sitter-markdown",
    )
    versions = {name: importlib.metadata.version(name) for name in required}
    for name in optional:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "NOT_INSTALLED"
    ripgrep = shutil.which("rg")
    if not ripgrep:
        raise RuntimeError("ripgrep is required")
    ripgrep_digest = hashlib.sha256()
    with Path(ripgrep).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            ripgrep_digest.update(block)
    signature = {
        "cache_schema": 1,
        "versions": versions,
        "python": list(sys.version_info[:3]),
        "platform": sys.platform,
        "architecture": platform.machine(),
        "frontends": {"java": java_frontend, "python": "heuristic", "go": "treesitter", "cpp": "treesitter", "csharp": "treesitter"},
        "capture": ["parameters", "fields"],
        "excluded_names": sorted(EXCLUDED_NAMES),
        "excluded_patterns": sorted(EXCLUDED_PATTERNS),
        "embeddings": False,
        "backend": "sqlite",
        "ripgrep_sha256": ripgrep_digest.hexdigest(),
    }
    if java_frontend == "javac":
        signature["java_frontend_index_contract"] = 2
    return json.dumps(signature, sort_keys=True, separators=(",", ":"))


def _graph_environment(directory: Path, executable: str, java_frontend: str = "heuristic") -> dict[str, str]:
    if java_frontend not in JAVA_FRONTENDS:
        raise ValueError("java_frontend must be heuristic or javac")
    environment = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith("CGR_") and key.upper() not in {"PYTHONPATH", "PYTHONHOME"}
    }
    home = directory / "h"
    home.mkdir(parents=True, exist_ok=True)
    environment.update({
        "SQLITE_GRAPH_PATH": str((directory / "graph.sqlite").resolve()),
        "GRAPH_BACKEND": "sqlite",
        "CGR_HOME": str(home.resolve()),
        "CGR_SKIP_EMBEDDINGS": "1",
        "JAVA_FRONTEND": java_frontend,
        "PYTHON_FRONTEND": "heuristic",
        "GO_FRONTEND": "treesitter",
        "CPP_FRONTEND": "treesitter",
        "CSHARP_FRONTEND": "treesitter",
        "CGR_EXECUTABLE": executable,
        "PYTHONUTF8": "1",
    })
    return environment


class IndexBuildError(RuntimeError):
    def __init__(self, failure: str):
        super().__init__(failure)
        self.failure = failure


def _service_index(
    service_id: str,
    service: dict[str, Any],
    executable: str,
    signature: str,
    service_index: int,
    service_total: int,
    java_frontend: str = "heuristic",
) -> tuple[CachedIndex, dict[str, str]]:
    output = {"stdout": "", "stderr": ""}
    repository = Path(service["repository_path"])

    def build(directory: Path, project_name: str, fingerprint: str) -> Path:
        started = time.monotonic()
        _emit_progress("replica_start", service_id=service_id, index=service_index, total=service_total)
        try:
            mirror = _mirror_repository(service_id, service, directory)
        except OSError as error:
            raise IndexBuildError("REPLICA_FAILED") from error
        if source_fingerprint(mirror) != fingerprint:
            raise SourceChangedError("Source changed while creating replica")
        _emit_progress("replica_done", service_id=service_id, index=service_index, total=service_total, elapsed=round(time.monotonic() - started, 2))
        environment = _graph_environment(directory, executable, java_frontend)
        index_started = time.monotonic()
        _emit_progress("index_start", service_id=service_id, index=service_index, total=service_total)
        try:
            index = _run_cgr([
                "start", "--repo-path", str(mirror), "--project-name", project_name,
                "--update-graph", "--no-start-stack", "--no-embeddings", "--capture", "parameters,fields",
            ], environment)
        except (OSError, UnicodeError, subprocess.SubprocessError) as error:
            _emit_progress("index_done", service_id=service_id, exit_code=-1, elapsed=round(time.monotonic() - index_started, 2))
            raise IndexBuildError("INDEX_FAILED") from error
        _emit_progress("index_done", service_id=service_id, exit_code=index.returncode, elapsed=round(time.monotonic() - index_started, 2))
        output["stdout"] = index.stdout[-12000:]
        output["stderr"] = index.stderr[-12000:]
        if index.returncode != 0:
            raise IndexBuildError("INDEX_FAILED")
        return mirror

    _emit_progress("cache_check", service_id=service_id, index=service_index, total=service_total)
    index = obtain_index(WORK_ROOT, service_id, repository, signature, build)
    _emit_progress("cache_ready", service_id=service_id, index=service_index, total=service_total, status=index.status)
    return index, output


def _symbols_for_service(evidence: dict[str, Any], service_id: str) -> list[dict[str, Any]]:
    symbols: dict[tuple[str, str, str | None, int | None], dict[str, Any]] = {}
    service_evidence = next((
        item for item in evidence.get("services", []) if item.get("service_id") == service_id
    ), {})
    for match in evidence.get("route_matches", []):
        if match.get("service_id") != service_id:
            continue
        key = (match.get("qualified_class", ""), match.get("method_name", ""),
               match.get("source"), match.get("line"))
        matched_path = str(match.get("matched_path") or "").rstrip("/")
        observed_path = str(match.get("safe_path") or "").rstrip("/")
        route_score = (
            int(bool(matched_path) and matched_path == observed_path),
            sum(not (part.startswith("{") and part.endswith("}")) for part in matched_path.split("/")),
        )
        item = symbols.get(key)
        if item is None or route_score > item.get("_route_score", (-1, -1)):
            item = {
            "qualified_class": key[0],
            "method_name": key[1],
            "source_path": match.get("source"),
            "source_line": match.get("line"),
            "_route_score": route_score,
            "observed_as": [{
                "kind": "http_route",
                "http_method": match.get("http_method"),
                "path": match.get("safe_path"),
                "source_row": match.get("observation_source_row"),
            }],
            }
            symbols[key] = item
        elif route_score == item.get("_route_score"):
            item["observed_as"].append({
                "kind": "http_route",
                "http_method": match.get("http_method"),
                "path": match.get("safe_path"),
                "source_row": match.get("observation_source_row"),
            })

    for exchange in evidence.get("feign_exchanges", []):
        if exchange.get("source_service_id") != service_id or not exchange.get("source_interface"):
            continue
        class_name = exchange["source_interface"]
        method_name = exchange.get("client_method") or ""
        source_path = exchange.get("client_method_source")
        source_line = exchange.get("client_method_line")
        if source_line is None:
            candidates = []
            actual_path = str(exchange.get("request", {}).get("route") or "").rstrip("/")
            actual_method = exchange.get("request", {}).get("http_method")
            for client in service_evidence.get("resolved_feign_clients", []):
                if client.get("qualified_interface") != class_name:
                    continue
                for endpoint in client.get("endpoints", []):
                    endpoint_path = str(endpoint.get("path") or "").rstrip("/")
                    if (
                        endpoint.get("path_resolved")
                        and endpoint.get("http_method") == actual_method
                        and endpoint_path
                        and actual_path.endswith(endpoint_path)
                        and endpoint.get("source")
                        and endpoint.get("line") is not None
                    ):
                        candidates.append((endpoint["source"], endpoint["line"]))
            if len(candidates) == 1:
                source_path, source_line = candidates[0]
        key = (class_name, method_name, source_path, source_line)
        item = symbols.setdefault(key, {
            "qualified_class": class_name,
            "method_name": method_name,
            "source_path": source_path,
            "source_line": source_line,
            "observed_as": [],
        })
        item["observed_as"].append({
            "kind": "feign_exchange",
            "exchange_id": exchange.get("id"),
            "contract_status": exchange.get("contract_status"),
            "http_method": exchange.get("request", {}).get("http_method"),
            "path": exchange.get("request", {}).get("route"),
        })
    for item in symbols.values():
        item.pop("_route_score", None)
    return list(symbols.values())


def _query_case_symbols(
    service_id: str,
    evidence: dict[str, Any],
    mirror: Path,
    project_name: str,
    environment: dict[str, str],
    service_index: int = 1,
    service_total: int = 1,
) -> list[dict[str, Any]]:
    return query_symbols(service_id, _symbols_for_service(evidence, service_id),
                         mirror, project_name, environment, service_index, service_total)


def query_symbols(
    service_id: str,
    symbols: list[dict[str, Any]],
    mirror: Path,
    project_name: str,
    environment: dict[str, str],
    service_index: int = 1,
    service_total: int = 1,
) -> list[dict[str, Any]]:
    """Query explicit static symbols without fabricating HTTP or Feign observations."""
    _emit_progress(
        "symbols_start", service_id=service_id, total=len(symbols),
        service_index=service_index, service_total=service_total,
    )
    queries = []
    for symbol_index, symbol in enumerate(symbols, start=1):
        _emit_progress(
            "symbol_start", service_id=service_id, index=symbol_index, total=len(symbols),
            service_index=service_index, service_total=service_total,
        )
        qualified_name = f"{symbol['qualified_class']}.{symbol['method_name']}"
        try:
            resolve = _run_cgr([
                "graph", "resolve", qualified_name, "--project", project_name, "--repo-path", str(mirror),
            ], environment)
        except (OSError, UnicodeError, subprocess.SubprocessError):
            resolve = subprocess.CompletedProcess(args=[], returncode=-1, stdout="", stderr="")
        try:
            candidates = json.loads(resolve.stdout) if resolve.returncode == 0 else None
        except json.JSONDecodeError:
            candidates = None
        if not isinstance(candidates, list) or not all(isinstance(item, dict) for item in candidates):
            candidates = None
        resolve_status = "FAILED" if resolve.returncode != 0 else "INVALID_OUTPUT" if candidates is None else "PARSED"
        candidates = candidates or []
        source_suffix = (symbol.get("source_path") or "").replace("\\", "/")
        if source_suffix:
            candidates = [item for item in candidates if str(item.get("path", "")).replace("\\", "/").endswith(source_suffix)]
        source_line = symbol.get("source_line")
        if source_line is not None:
            candidates = [item for item in candidates if item.get("start_line") == source_line]
        candidates = [
            item for item in candidates
            if item.get("label") == "Method"
            and isinstance(item.get("qualified_name"), str)
            and item["qualified_name"].split("(", 1)[0].endswith(f".{symbol['method_name']}")
        ]
        unique_candidate = candidates[0] if len(candidates) == 1 else None
        query = {
            **symbol,
            "qualified_name_query": qualified_name,
            "resolve_exit_code": resolve.returncode,
            "resolve_candidate_count": len(candidates),
            "resolved_qualified_name": unique_candidate.get("qualified_name") if unique_candidate else None,
            "resolved_source_path": unique_candidate.get("path") if unique_candidate else None,
            "resolution_status": (
                resolve_status if resolve_status != "PARSED"
                else "RESOLVED_UNIQUE" if unique_candidate else "AMBIGUOUS" if candidates else "NOT_FOUND"
            ),
            "resolve_stderr": resolve.stderr[-8000:],
        }
        if unique_candidate:
            try:
                callees = _run_cgr([
                    "graph", "callees", unique_candidate["qualified_name"],
                    "--depth", str(GRAPH_DEPTH), "--project", project_name, "--repo-path", str(mirror),
                ], environment)
            except (OSError, UnicodeError, subprocess.SubprocessError):
                callees = subprocess.CompletedProcess(args=[], returncode=-1, stdout="", stderr="")
            try:
                callee_items = json.loads(callees.stdout) if callees.returncode == 0 else None
            except json.JSONDecodeError:
                callee_items = None
            if not isinstance(callee_items, list) or not all(isinstance(item, dict) for item in callee_items):
                callee_items = None
            query.update({
                "callees_exit_code": callees.returncode,
                "callees_output_status": "PARSED" if callee_items is not None else "INVALID_OR_FAILED",
                "callee_count": len(callee_items) if callee_items is not None else 0,
                "callees": [
                    {"qualified_name": item.get("qualified_name"), "path": item.get("callee_path") or item.get("path"),
                     "depth": item.get("depth"), "resolution": item.get("resolution")}
                    for item in (callee_items or [])
                ],
                "callees_stderr": callees.stderr[-8000:],
            })
        queries.append(query)
        _emit_progress(
            "symbol_done", service_id=service_id, index=symbol_index, total=len(symbols),
            service_index=service_index, service_total=service_total,
            status=query["resolution_status"], callees=query.get("callee_count", 0),
            callees_status=query.get("callees_output_status", "NOT_REQUESTED"),
        )
    return queries


def run_graph(
    case_dir: Path,
    service_ids: list[str],
    catalog_path: Path,
    java_frontend: str = "heuristic",
) -> Path:
    if java_frontend not in JAVA_FRONTENDS:
        raise ValueError("java_frontend must be heuristic or javac")
    _emit_progress("worker_start", total=len(service_ids))
    executable = _cgr_executable()
    if not executable:
        raise RuntimeError("cgr is not installed; install requirements-cgr.txt in .venv-cgr")
    if not shutil.which("rg"):
        raise RuntimeError("ripgrep (rg) is required by code-graph-rag and is not on PATH")

    manifest, evidence = _load_evidence(case_dir)
    evidence_path = case_dir / manifest["artifacts"]["evidence"]
    evidence_sha256 = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
    selected = set(service_ids)
    missing = selected - set(manifest.get("service_ids", []))
    if missing:
        raise ValueError(f"Services are not selected in this case: {', '.join(sorted(missing))}")
    catalog_digest = manifest.get("microservice_catalog_sha256")
    if catalog_digest and hashlib.sha256(catalog_path.read_bytes()).hexdigest() != catalog_digest:
        raise ValueError("Catalog changed after case evidence was generated")
    catalog_services = _load_services(catalog_path)
    if catalog_digest and hashlib.sha256(catalog_path.read_bytes()).hexdigest() != catalog_digest:
        raise ValueError("Catalog changed while being read")
    workspace = graph_workspace(WORK_ROOT, manifest["case_id"])
    workspace.mkdir(parents=True, exist_ok=False)

    signature = _index_signature(java_frontend)
    projects = []

    for service_index, service_id in enumerate(service_ids, start=1):
        service_started = time.monotonic()
        service = catalog_services.get(service_id)
        if service is None:
            _emit_progress("replica_failed", service_id=service_id, reason="CATALOG_NOT_FOUND")
            projects.append({"service_id": service_id, "index_exit_code": -1, "failure": "CATALOG_NOT_FOUND", "queries": []})
            continue
        try:
            cached, index_output = _service_index(
                service_id, service, executable, signature, service_index, len(service_ids), java_frontend
            )
        except (OSError, ValueError, RuntimeError) as error:
            failure = error.failure if isinstance(error, IndexBuildError) else "SOURCE_CHANGED" if isinstance(error, SourceChangedError) else "INDEX_FAILED"
            if failure == "REPLICA_FAILED":
                _emit_progress("replica_failed", service_id=service_id, reason=failure)
            else:
                _emit_progress("cache_failed", service_id=service_id, reason=failure)
            projects.append({"service_id": service_id, "index_exit_code": -1, "failure": failure, "queries": []})
            continue
        mirror = cached.mirror
        project_name = cached.project_name
        environment = _graph_environment(cached.directory, executable, java_frontend)
        project_result = {
            "service_id": service_id,
            "project_name": project_name,
            "source_mirror": str(mirror),
            "index_path": str(cached.directory / "graph.sqlite"),
            "index_cache_key": cached.cache_key,
            "source_fingerprint": cached.fingerprint,
            "index_status": cached.status,
            "index_exit_code": 0,
            "index_stdout": index_output["stdout"],
            "index_stderr": index_output["stderr"],
            "queries": [],
        }
        case_service = next((item for item in evidence.get("services", []) if item.get("service_id") == service_id), {})
        case_fingerprint = case_service.get("source_fingerprint")
        if not isinstance(case_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", case_fingerprint):
            case_fingerprint = None
        project_result["case_source_status"] = "UNVERIFIED" if case_fingerprint is None else "MATCH" if case_fingerprint == cached.fingerprint else "MISMATCH"
        try:
            with index_lock(WORK_ROOT, cached.cache_key):
                if project_result["case_source_status"] == "MISMATCH" or case_service.get("source_snapshot_status") == "SOURCE_CHANGED":
                    raise SourceChangedError("Index source differs from case evidence")
                if source_fingerprint(Path(service["repository_path"])) != cached.fingerprint:
                    raise SourceChangedError("Source changed before querying the index")
                project_result["queries"] = _query_case_symbols(
                    service_id, evidence, mirror, project_name, environment, service_index, len(service_ids)
                )
                if source_fingerprint(Path(service["repository_path"])) != cached.fingerprint:
                    raise SourceChangedError("Source changed while querying the index")
        except (OSError, ValueError, RuntimeError) as error:
            project_result["index_exit_code"] = -1
            project_result["failure"] = "SOURCE_CHANGED" if isinstance(error, SourceChangedError) else "QUERY_FAILED"
            project_result["queries"] = []
            _emit_progress("cache_failed", service_id=service_id, reason=project_result["failure"])
        projects.append(project_result)
        _emit_progress("service_done", service_id=service_id, index=service_index, total=len(service_ids), elapsed=round(time.monotonic() - service_started, 2))

    if hashlib.sha256(evidence_path.read_bytes()).hexdigest() != evidence_sha256:
        raise ValueError("Evidence changed while the graph was being generated")
    report_path = workspace / "graph-report.json"
    report_path.write_text(json.dumps({
        "case_id": manifest["case_id"],
        "environment": manifest.get("environment"),
        "evidence_sha256": evidence_sha256,
        "mode": "READ_ONLY_STATIC_CODE_GRAPH",
        "runtime_execution_performed": False,
        "source_repositories_modified": False,
        "replica_strategy": "FULL_REPOSITORY_EXCLUDING_GIT_BUILDS_CONFIG_AND_DATA_FILES",
        "index_mode": "PER_SERVICE_REUSABLE",
        "java_frontend": java_frontend,
        "query_depth": GRAPH_DEPTH,
        "projects": projects,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _emit_progress("report_ready", total=len(projects))
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated static Code-Graph-RAG analysis for one case")
    parser.add_argument("--case-dir", type=Path, required=True, help="Analyzer case directory containing manifest and evidence")
    parser.add_argument("--service", action="append", default=[], dest="service_ids", help="Selected service to index; repeatable")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--java-frontend", choices=sorted(JAVA_FRONTENDS), default="heuristic")
    parser.add_argument("--attach-report", type=Path, help="Export a graph report into this case without reindexing")
    args = parser.parse_args()
    try:
        if args.attach_report:
            if args.service_ids:
                raise ValueError("--attach-report cannot be combined with --service")
            report = export_graph_context(args.case_dir.resolve(), args.attach_report.resolve())
        else:
            if not args.service_ids:
                raise ValueError("select at least one --service")
            report = run_graph(args.case_dir.resolve(), args.service_ids, args.catalog.resolve(), args.java_frontend)
    except Exception as error:
        _emit_progress("worker_error", error_type=type(error).__name__)
        print(f"Graph analysis failed: {type(error).__name__}", file=sys.stderr)
        return 2
    print(f"Graph artifact: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())