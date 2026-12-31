from __future__ import annotations

import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Iterator

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from as_is_analyzer.utils.redaction import redact_sensitive_text
from .cgr_facts import attribute
from .java_dispatch import DispatchIndex
from .spring_dispatch import SpringIndex
from .java_logging import active_method, log_site


CLASS_NODES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
METHOD_NODES = {"method_declaration", "constructor_declaration"}
BRANCH_NODES = {
    "if_statement", "switch_expression", "switch_statement", "ternary_expression",
    "while_statement", "do_statement", "for_statement", "enhanced_for_statement",
}
SKIP_DIRS = {".git", ".venv", "target", "build", "out", "node_modules", "generated-sources"}
TABLE_ANNOTATION = re.compile(r"@(?:[\w$]+\.)*Table\s*\(([^)]*)\)")
TABLE_NAME = re.compile(r"\bname\s*=\s*['\"]([^'\"]+)['\"]")
ENTRY_ANNOTATION = re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\b")
PACKAGE_DECLARATION = re.compile(r"(?m)^\s*package\s+([\w.]+)\s*;")
FEIGN_ANNOTATION = re.compile(r"@(?:[\w$]+\.)*FeignClient\s*(?:\((.*?)\))?", re.DOTALL)
FEIGN_ARGUMENT = re.compile(r"\b(name|value|contextId|url|path)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
FEIGN_POSITIONAL = re.compile(r"@(?:[\w$]+\.)*FeignClient\s*\(\s*\"([^\"]+)\"")
MAPPING_ANNOTATION = re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\s*(?:\(([^)]*)\))?")
PATH_ARGUMENT = re.compile(r"\b(?:path|value)\s*=\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')")
POSITIONAL_PATH = re.compile(r"^\s*(\{[^}]*\}|\"[^\"]*\"|'[^']*')")
STRING_VALUE = re.compile(r"\"([^\"]*)\"|'([^']*)'")


def _walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _class_name(node: Node) -> str:
    name = node.child_by_field_name("name")
    return _text(name) or "<anonymous>"


def _containing_class(node: Node) -> str:
    class_node = _containing_class_node(node)
    return _class_name(class_node) if class_node is not None else "<top-level>"


def _containing_class_node(node: Node) -> Node | None:
    parent = node.parent
    while parent is not None:
        if parent.type in CLASS_NODES:
            return parent
        parent = parent.parent
    return None


def _mapping_annotations(modifiers: str) -> list[tuple[str, list[str], str]]:
    mappings = []
    for match in MAPPING_ANNOTATION.finditer(modifiers):
        annotation, arguments = match.group(1), (match.group(2) or "").strip()
        path_argument = PATH_ARGUMENT.search(arguments) or POSITIONAL_PATH.search(arguments)
        paths = [first or second for first, second in STRING_VALUE.findall(path_argument.group(1))] if path_argument else [""]
        http_method = annotation.upper() if annotation != "Request" else "unknown"
        if annotation == "Request":
            method_match = re.search(r"RequestMethod\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", arguments)
            if method_match:
                http_method = method_match.group(1)
        mappings.append((http_method, paths or [""], f"@{annotation}Mapping"))
    return mappings


def _join_route(base: str, method_path: str) -> str:
    if not base:
        return method_path or "/"
    if not method_path:
        return base
    return f"/{base.strip('/')}/{method_path.strip('/')}".replace("//", "/")


def _method_id(path: str, class_name: str, node: Node) -> tuple[str, str, str]:
    name_node = node.child_by_field_name("name")
    name = _text(name_node) or "<initializer>"
    parameters = _text(node.child_by_field_name("parameters"))
    method_id = f"{path}::{class_name}#{name}{parameters}"
    return method_id, name, parameters


def _own_descendants(node: Node) -> Iterator[Node]:
    for child in node.children:
        if child.type in METHOD_NODES or child.type in CLASS_NODES:
            continue
        yield child
        yield from _own_descendants(child)


def analyze_java_graph(target: Path, max_files: int = 10000, *,
                       source_roots: list[Path] | None = None, semantic: bool = False,
                       profiles: list[str] | None = None, log_sites: list | None = None) -> dict:
    """Build a static, evidence-linked Java call/control graph without executing code."""
    root = target.resolve()
    if not root.exists():
        raise FileNotFoundError(f"Java analysis target does not exist: {root}")
    if source_roots is not None:
        files = sorted({path for directory in source_roots for path in directory.rglob("*.java")
                        if path.resolve().is_relative_to(root)
                        and not any(part in SKIP_DIRS for part in path.relative_to(root).parts)})
    elif root.is_file():
        files = [root] if root.suffix.casefold() == ".java" else []
    else:
        files = sorted(
            path for path in root.rglob("*.java")
            if path.resolve().is_relative_to(root) and not any(part in SKIP_DIRS for part in path.relative_to(root).parts)
        )
    if len(files) > max_files:
        raise ValueError(f"Java target contains {len(files)} files; limit is {max_files}")

    parser = Parser(Language(tree_sitter_java.language()))
    methods: list[dict] = []
    raw_calls: list[dict] = []
    branches: list[dict] = []
    exceptions: list[dict] = []
    tables: list[dict] = []
    parse_errors: list[dict] = []
    method_lookup: dict[tuple[str, str], list[str]] = defaultdict(list)
    endpoint_methods: list[str] = []
    feign_clients: list[dict] = []
    feign_client_classes: set[str] = set()
    feign_method_ids: list[str] = []

    declarations = defaultdict(list)
    dispatch = DispatchIndex()
    spring = SpringIndex(profiles)
    contents = {}
    module = {}
    roots = sorted(source_roots or [], key=lambda path: len(path.parts), reverse=True)
    for path in files:
        source = path.read_bytes()
        parsed = parser.parse(source)
        package_match = PACKAGE_DECLARATION.search(source.decode("utf-8", errors="replace"))
        package_name = package_match.group(1) if package_match else ""
        relative = path.relative_to(root).as_posix() if root.is_dir() else path.name
        if semantic:
            contents[relative] = source
            dispatch.add_file(parsed.root_node, package_name)
        module_name = next((r.relative_to(root).as_posix() for r in roots if path.is_relative_to(r)), ".")
        if parsed.root_node.has_error:
            parse_errors.append({"source": relative, "status": "partial_parse", "evidence_status": "CODE_CONFIRMED"})

        for node in _walk(parsed.root_node):
            if node.type in CLASS_NODES:
                class_name = _class_name(node)
                qualified_class = f"{package_name}.{class_name}" if package_name else class_name
                if semantic:
                    dispatch.add_class(node, qualified_class)
                    spring.add_class(node, qualified_class, relative, dispatch.qualify)
                annotation_nodes = [item for item in _walk(node) if item.type == "annotation"]
                for annotation in annotation_nodes:
                    match = TABLE_ANNOTATION.search(_text(annotation))
                    if match:
                        table_match = TABLE_NAME.search(match.group(1))
                        if table_match:
                            tables.append({
                                "name": table_match.group(1),
                                "entity_class": class_name,
                                "source": relative,
                                "line": annotation.start_point.row + 1,
                                "evidence_status": "CODE_CONFIRMED",
                                "discovery": "explicit @Table annotation",
                            })
                class_modifiers = next((child for child in node.children if child.type == "modifiers"), None)
                for match in FEIGN_ANNOTATION.finditer(_text(class_modifiers)):
                    args = match.group(1) or ""
                    values = {}
                    for argument in FEIGN_ARGUMENT.finditer(args):
                        values[argument.group(1)] = argument.group(2) or argument.group(3) or ""
                    positional = FEIGN_POSITIONAL.search(_text(class_modifiers))
                    client_name = values.get("name") or values.get("value") or values.get("contextId") or (positional.group(1) if positional else None)
                    feign_clients.append({
                        "client_name": client_name,
                        "context_id": values.get("contextId"),
                        "url_expression": values.get("url"),
                        "path_expression": values.get("path"),
                        "interface": class_name,
                        "qualified_interface": qualified_class,
                        "source": relative,
                        "line": node.start_point.row + 1,
                        "evidence_status": "CODE_CONFIRMED",
                    })
                    feign_client_classes.add(qualified_class)

            if node.type not in METHOD_NODES:
                continue
            class_name = _containing_class(node)
            qualified_class = f"{package_name}.{class_name}" if package_name else class_name
            method_id, method_name, parameters = _method_id(relative, class_name, node)
            modifiers = next((child for child in node.children if child.type == "modifiers"), None)
            modifier_text = _text(modifiers)
            method_mappings = _mapping_annotations(modifier_text)
            class_node = _containing_class_node(node)
            class_modifiers = next(
                (child for child in class_node.children if child.type == "modifiers"), None
            ) if class_node is not None else None
            class_mappings = [
                item for item in _mapping_annotations(_text(class_modifiers)) if item[2] == "@RequestMapping"
            ]
            feign_definition = next((
                client for client in feign_clients
                if client["source"] == relative and client["interface"] == class_name
            ), None)
            feign_base_path = feign_definition.get("path_expression") if feign_definition else None
            feign_base_paths = [feign_base_path] if feign_base_path else []
            base_paths = class_mappings[-1][1] if class_mappings else feign_base_paths or [""]
            endpoint_paths = [
                {"method": http_method, "path": _join_route(base, method_path), "annotation": annotation}
                for http_method, paths, annotation in method_mappings
                for base in base_paths
                for method_path in paths
            ]
            is_feign_method = qualified_class in feign_client_classes
            is_entrypoint = bool(method_mappings) and not is_feign_method
            method = {
                "id": method_id,
                "class": class_name,
                "qualified_class": qualified_class,
                "name": method_name,
                "parameters": parameters,
                "source": relative,
                "line": node.start_point.row + 1,
                "entrypoint": is_entrypoint,
                "endpoints": endpoint_paths,
                "evidence_status": "CODE_CONFIRMED",
            }
            token = node.child_by_field_name("name")
            if token:
                pos = token.start_point
                declarations[relative, pos.row + 1, pos.column, method_name].append(method_id)
                if semantic:
                    dispatch.add_method(node, qualified_class, method_id, method_name, modifier_text)
            module[method_id] = module_name
            method["source_root"] = module_name
            methods.append(method)
            method_lookup[(qualified_class, method_name)].append(method_id)
            if is_entrypoint:
                endpoint_methods.append(method_id)
            if is_feign_method:
                feign_method_ids.append(method_id)

            index_logs = (log_sites is not None and not parsed.root_node.has_error
                          and active_method(class_node, node, profiles))
            for child in _own_descendants(node):
                if child.type == "method_invocation":
                    name = _text(child.child_by_field_name("name"))
                    receiver = _text(child.child_by_field_name("object")) or None
                    point = child.child_by_field_name("name").start_point
                    if (index_logs and name in {"trace", "debug", "info", "warn", "error"}
                            and (receiver or "").removeprefix("this.").casefold() in {"log", "logger"}):
                        site = log_site(child, method_id, qualified_class, name)
                        if site:
                            log_sites.append(dict(site, source=relative, method=method_name))
                    raw_calls.append({
                        "site_line": point.row + 1,
                        "column": point.column,
                        "source_method": method_id,
                        "target_name": name,
                        "receiver": receiver,
                        "class": qualified_class,
                        "source": relative,
                        "line": child.start_point.row + 1,
                    })
                elif child.type in BRANCH_NODES:
                    condition = child.child_by_field_name("condition")
                    if condition is None:
                        condition = child.child_by_field_name("value")
                    branches.append({
                        "method_id": method_id,
                        "kind": child.type,
                        "condition": redact_sensitive_text(_text(condition)[:500]) or None,
                        "source": relative,
                        "line": child.start_point.row + 1,
                        "evidence_status": "CODE_CONFIRMED",
                        "business_rule_confirmed": False,
                    })
                elif child.type == "catch_clause":
                    catch_parameter = next((item for item in child.children if item.type == "catch_formal_parameter"), None)
                    exceptions.append({
                        "method_id": method_id,
                        "kind": "catch",
                        "declaration": redact_sensitive_text(_text(catch_parameter)[:300]),
                        "source": relative,
                        "line": child.start_point.row + 1,
                        "evidence_status": "CODE_CONFIRMED",
                    })
                elif child.type == "throw_statement":
                    exceptions.append({
                        "method_id": method_id,
                        "kind": "throw",
                        "declaration": redact_sensitive_text(_text(child)[:300]),
                        "source": relative,
                        "line": child.start_point.row + 1,
                        "evidence_status": "CODE_CONFIRMED",
                    })

    calls, external, provider = attribute(contents) if semantic else ({}, set(), "DISABLED")
    contents.clear()
    implementations = dispatch.candidates()
    call_edges = []
    unresolved_calls = []
    method_index = {m["id"]: m for m in methods}
    endpoint_methods = [key for key in endpoint_methods if method_index[key]["qualified_class"] not in spring.disabled]
    feign_method_ids = [key for key in feign_method_ids if method_index[key]["qualified_class"] not in spring.disabled]
    contract_lookup = defaultdict(list)
    for method in methods:
        contract_lookup[method["qualified_class"], method["name"]].append(method["id"])
    bindings = []
    managed = set()
    for call in raw_calls:
        site = (call["source"], call["site_line"], call["column"], call["target_name"])
        candidates = method_lookup.get((call["class"], call["target_name"]), [])
        local = call["receiver"] in (None, "this")
        resolution = "external_or_ambiguous"
        target = None
        if site in calls:
            matches = declarations.get((*calls[site], call["target_name"]), [])
            if len(matches) == 1:
                target = matches[0]
                resolution = "cgr_javac_declaration"
            else:
                resolution = "unmatched_declaration"
        elif site in external:
            resolution = "javac_external"
        elif local and len(candidates) == 1:
            target = candidates[0]
            resolution = "same_class_unique_name"
        evidence = {k: v for k, v in call.items() if k != "class"}
        evidence.update(resolution=resolution, evidence_status="CODE_CONFIRMED")
        if not target and site not in external and site not in calls:
            injection = spring.injections.get((call["class"], (call["receiver"] or "").removeprefix("this.")))
            if injection:
                contracts = contract_lookup[injection["contract"], call["target_name"]]
                if len(contracts) == 1:
                    target = contracts[0]
                    evidence.update(resolution="injected_unique_declaration", evidence_status="INFERRED")
        binding = spring.resolve(call, target, method_index, implementations)
        if binding:
            bindings.append(binding)
            evidence["spring_resolution"] = binding["resolution"]
            if target:
                managed.add((call["source_method"], target, call["site_line"], call["column"]))
            if binding["resolution"] == "JPA_PROXY":
                # An inherited Spring Data method has no local declaration. It ends at the proxy.
                continue
        if target:
            call_edges.append(dict(evidence, target_method=target))
        else:
            unresolved_calls.append(dict(evidence, candidate_methods=candidates if local else []))

    dispatch_edges = [
        {"source_method": contract, "target_method": candidate,
         "resolution": "implementation_candidate", "evidence_status": "INFERRED",
         "candidate_count": len(options)}
        for contract, options in implementations.items() for candidate in options
    ]
    adjacency: dict[str, list[str]] = defaultdict(list)
    unmanaged = set()
    for edge in call_edges:
        if edge.get("spring_resolution") in {None, "SELECTED", "FEIGN_PROXY"}:
            adjacency[edge["source_method"]].append(edge["target_method"])
        site = (edge["source_method"], edge["target_method"], edge["site_line"], edge["column"])
        if site not in managed:
            unmanaged.add(edge["target_method"])
    for edge in dispatch_edges:
        if edge["source_method"] in unmanaged:
            adjacency[edge["source_method"]].append(edge["target_method"])
    for binding in bindings:
        if binding["resolution"] == "SELECTED":
            adjacency[binding["source_method"]].append(binding["target_method"])
    reachable = set(endpoint_methods)
    queue = deque(endpoint_methods)
    while queue:
        current = queue.popleft()
        for called in adjacency[current]:
            if called not in reachable:
                reachable.add(called)
                queue.append(called)

    relevant_method_ids = reachable | set(feign_method_ids)
    relevant_method_ids.update(e["target_method"] for e in call_edges if e["source_method"] in reachable)
    scoped_call_edges = [edge for edge in call_edges if edge["source_method"] in reachable]
    scoped_unresolved_calls = [call for call in unresolved_calls if call["source_method"] in reachable]
    scoped_branches = [branch for branch in branches if branch["method_id"] in reachable]
    scoped_exceptions = [item for item in exceptions if item["method_id"] in reachable]
    scoped_methods = [method for method in methods if method["id"] in relevant_method_ids]
    scoped_feign_classes = {method["qualified_class"] for method in scoped_methods if method["id"] in feign_method_ids}
    scoped_feign_clients = [client for client in feign_clients if client["qualified_interface"] in scoped_feign_classes]

    scoped_bindings = [b for b in bindings if b["source_method"] in reachable]
    scoped_dispatch = [e for e in dispatch_edges if e["source_method"] in reachable and e["source_method"] in unmanaged]
    scoped_dispatch.extend({**b, "source_method": b["contract_method"], "caller": b["source_method"],
                            "resolution": "spring_implementation"}
                           for b in scoped_bindings if b["resolution"] == "SELECTED"
                           and b["contract_method"] != b["target_method"])
    proxy_edges = [b for b in scoped_bindings if b["resolution"] in {"FEIGN_PROXY", "JPA_PROXY"}]
    unresolved_beans = [item for item in scoped_bindings if item["resolution"] not in
                        {"SELECTED", "FEIGN_PROXY", "JPA_PROXY"}]
    incomplete = (parse_errors or scoped_unresolved_calls or scoped_dispatch or unresolved_beans
                  or (semantic and provider not in {"AVAILABLE", "NO_SOURCES"}))
    return {
        "engine": "tree-sitter-java+cgr-javac" if provider == "AVAILABLE" else "tree-sitter-java",
        "semantic_provider": provider,
        "implementation_edges": scoped_dispatch,
        "spring_profiles": sorted(spring.active) if spring.active is not None else None,
        "spring_bindings": scoped_bindings,
        "spring_proxy_count": len(proxy_edges),
        "proxy_edges": proxy_edges,
        "spring_unresolved_count": len(unresolved_beans),
        "resolved_call_count": len(call_edges),
        "javac_internal_count": len(calls),
        "javac_external_count": sum(c["resolution"] == "javac_external" for c in unresolved_calls),
        "javac_bound_count": sum(e["resolution"] == "cgr_javac_declaration" for e in call_edges),
        "cross_module_call_count": sum(
            module[edge["source_method"]] != module[edge["target_method"]] for edge in call_edges
        ),
        "analysis_status": "PARTIAL" if incomplete else "IMPLEMENTED",
        "target": root.as_posix(),
        "java_file_count": len(files),
        "total_method_count": len(methods),
        "scoped_method_count": len(scoped_methods),
        "omitted_unreachable_method_count": len(methods) - len(scoped_methods),
        "total_call_count": len(raw_calls),
        "scoped_call_count": len(scoped_call_edges) + len(scoped_unresolved_calls)
                             + sum(b["resolution"] == "JPA_PROXY" for b in scoped_bindings),
        "parse_errors": parse_errors,
        "entrypoint_method_ids": endpoint_methods,
        "reachable_method_ids": sorted(reachable),
        "feign_method_ids": feign_method_ids,
        "methods": scoped_methods,
        "call_edges": scoped_call_edges,
        "unresolved_calls": scoped_unresolved_calls,
        "branches": scoped_branches,
        "exceptions": scoped_exceptions,
        "tables": tables,
        "feign_clients": scoped_feign_clients,
        "limitations": [
            "Static syntax does not prove runtime execution.",
            "Calls through dependency injection, reflection, proxies, overloads, and external libraries can remain unresolved.",
            "A branch condition is code evidence, not a confirmed business rule.",
        ],
    }