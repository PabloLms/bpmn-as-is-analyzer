from __future__ import annotations

import re
from pathlib import Path

from as_is_analyzer.code_analysis.build_files import analyze_build_files
from as_is_analyzer.code_analysis.java_graph import analyze_java_graph


IMPLEMENTED_ANALYZERS = {
    "java_spring_rest": "PARTIAL",
    "java_call_graph": "PARTIAL",
    "java_bytecode_sootup_call_graph": "PARTIAL",
    "spring_configuration": "PLANNED",
    "http_clients": "PARTIAL",
    "build_dependencies": "PARTIAL",
    "kafka": "PLANNED",
    "jpa_database": "PLANNED",
    "grpc": "PLANNED",
    "graphql": "PLANNED",
    "soap": "PLANNED",
    "messaging_other": "PLANNED",
    "sql": "PLANNED",
    "batch": "PLANNED",
    "security": "PLANNED",
    "transactions": "PLANNED",
    "resilience": "PLANNED",
    "cache": "PLANNED",
    "observability": "PLANNED",
    "integrations": "PLANNED",
}

CONTROLLER = re.compile(r"@(?:RestController|Controller)\b")
MAPPING = re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\s*(?:\(\s*([^)]*)\))?")
CLASS_NAME = re.compile(r"\bclass\s+(\w+)")
CALL_PATTERNS = re.compile(r"\b(?:RestTemplate|WebClient|FeignClient|RestClient)\b")
PATH_ARGUMENT = re.compile(r"\b(?:path|value)\s*=\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')")
POSITIONAL_PATH = re.compile(r"^\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')")
STRING_VALUE = re.compile(r"\"([^\"]*)\"|'([^']*)'")


def _mapping_paths(declaration: str) -> list[str]:
    argument = PATH_ARGUMENT.search(declaration) or POSITIONAL_PATH.search(declaration)
    if not argument:
        return []
    return [first or second for first, second in STRING_VALUE.findall(argument.group(1))]


def _route(base: str, method: str) -> str:
    if not base:
        return method
    if not method:
        return base
    return f"/{base.strip('/')}/{method.strip('/')}".replace("//", "/")


def _request_method(annotation: str, declaration: str) -> str:
    if annotation != "Request":
        return annotation.upper()
    match = re.search(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", declaration)
    return match.group(1) if match else "unknown"


def analyze_target(target: Path, *, semantic: bool = False, include_graph: bool = True,
                   profiles: list[str] | None = None) -> dict:
    """Extract basic Java REST/controller and HTTP-client evidence from one target tree."""
    root = target.resolve()
    if not root.exists():
        raise FileNotFoundError(f"Analysis target does not exist: {root}")
    files = [root] if root.is_file() else list(root.rglob("*.java"))
    controllers = []
    clients = []
    for path in sorted(files):
        if path.suffix != ".java":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if CONTROLLER.search(text):
            class_match = CLASS_NAME.search(text)
            class_position = class_match.start() if class_match else len(text)
            mappings = list(MAPPING.finditer(text))
            class_mappings = [item for item in mappings if item.start() < class_position and item.group(1) == "Request"]
            class_mapping = class_mappings[-1] if class_mappings else None
            base_paths = _mapping_paths(class_mapping.group(2) or "") if class_mapping else []
            if not base_paths:
                base_paths = [""]
            endpoints = []
            for match in mappings:
                if match.start() < class_position:
                    continue
                declaration = (match.group(2) or "").strip()
                method_paths = _mapping_paths(declaration) or [""]
                endpoints.append({
                    "annotation": f"@{match.group(1)}Mapping",
                    "declaration": declaration,
                    "method": _request_method(match.group(1), declaration),
                    "paths": [_route(base, route) for base in base_paths for route in method_paths],
                    "line": text.count("\n", 0, match.start()) + 1,
                })
            controllers.append({
                "class": class_match.group(1) if class_match else path.stem,
                "file": path.relative_to(root).as_posix() if root.is_dir() else path.name,
                "class_base_paths": base_paths if class_mapping else [],
                "endpoints": endpoints,
            })
        if CALL_PATTERNS.search(text):
            clients.append({
                "file": path.relative_to(root).as_posix() if root.is_dir() else path.name,
                "client_types": sorted(set(CALL_PATTERNS.findall(text))),
            })
    return {
        "target": root.as_posix(),
        "evidence_status": "CODE_CONFIRMED",
        "execution_observed": False,
        "controllers": controllers,
        "http_client_references": clients,
        **({"java_graph": analyze_java_graph(root, semantic=semantic, profiles=profiles)} if include_graph else {}),
        **analyze_build_files(root),
        "analyzer_capabilities": IMPLEMENTED_ANALYZERS,
    }
