"""Static Spring interactions. Request evaluation is local and never sends HTTP."""
import re
from importlib.util import find_spec
from urllib.parse import urlsplit

from tree_sitter import Language, Parser
import tree_sitter_java

from as_is_analyzer.code_analysis.java_graph import _walk

from as_is_analyzer.feign_resolution import _load_environment_properties
from as_is_analyzer.microservice_catalog import MicroserviceCatalog


def _sources(service):
    parser = Parser(Language(tree_sitter_java.language()))
    for root in service.source_roots:
        for path in sorted(root.rglob("*.java")):
            if path.is_file() and path.resolve().is_relative_to(service.repository_path):
                raw = bytearray(path.read_bytes())
                tree = parser.parse(bytes(raw))
                for node in _walk(tree.root_node):
                    if node.type in {"line_comment", "block_comment"}:
                        raw[node.start_byte:node.end_byte] = re.sub(rb"[^\n]", b" ", node.text)
                yield path.relative_to(service.repository_path).as_posix(), raw.decode("utf-8", errors="replace")


def _location(source, text, match):
    return {"source": source, "line": text.count("\n", 0, match.start()) + 1}


def _queue_inventory(service, properties, sources, broker):
    """Recognize default-exchange RabbitTemplate calls and declared queue listeners."""
    for source, text in sources:
        bindings = dict((var, key) for key, var in re.findall(
            r'@Value\("\$\{([\w.-]+)\}"\)\s+String\s+(\w+)', text))
        for method, pattern in [
            ("publisher", r'\b(\w+)\.convertAndSend\(\s*""\s*,\s*(\w+)\s*,'),
            ("listener", r'@RabbitListener\(\s*(?:queuesToDeclare\s*=\s*@Queue\(\s*(?:value\s*=\s*)?|queues\s*=\s*)"\$\{([\w.-]+)\}"'),
        ]:
            for match in re.finditer(pattern, text):
                if method == "publisher":
                    receiver, variable = match.groups()
                    if not re.search(r'\bRabbitTemplate\s+' + re.escape(receiver) + r'\b', text):
                        continue
                    key = bindings.get(variable)
                else:
                    key = match[1]
                yield {"service": service.service_id, "role": method, "property": key,
                       "queue": properties.get(key), "_broker": broker, **_location(source, text, match)}


def _guards(node):
    """Collect enclosing conditions without executing Java or assuming a branch was taken."""
    result = []
    while node.parent and node.parent.type != "method_declaration":
        parent = node.parent
        if parent.type in {"if_statement", "ternary_expression"}:
            condition = parent.child_by_field_name("condition")
            if condition is not None and node != condition:
                text = " ".join(condition.text.decode("utf-8").split())
                result.append("!(" + text + ")" if node == parent.child_by_field_name("alternative") else text)
        node = parent
    return list(reversed(result))


def _callback_sites(source, text, dynamic, records):
    """Join injected record arguments to URI variables and Feign invocation sites."""
    constructor = re.search(r'this\.(\w+)\s*=\s*new\s+(\w+)\(([^()]*)\)', text)
    if not constructor:
        return
    field, record, args = constructor.groups()
    props = {param: key for key, param in re.findall(
        r'@Value\("\$\{([\w.-]+)\}"\)\s+String\s+(\w+)', text)}
    parameters = [arg.strip() for arg in args.split(",")]
    components = records.get(record, [])
    if len(components) != len(parameters):
        return
    configured = {name: props[param] for name, param in zip(components, parameters) if param in props}
    if not configured:
        return
    tree = Parser(Language(tree_sitter_java.language())).parse(text.encode())
    for binding in re.finditer(
        rf'URI\s+(\w+)\s*=\s*(\w+)\(\w+\.(\w+)\(\),\s*{field}\.(\w+)\(\)\)', text
    ):
        var, validator, name, route = binding.groups()
        if name != route or name not in configured:
            continue
        for call in re.finditer(rf'\b(\w+)\.(\w+)\(\s*{var}\s*,', text):
            receiver, method = call.groups()
            for interface, contract in dynamic:
                if method != contract["name"] or not re.search(rf'\b{interface}\s+{receiver}\b', text):
                    continue
                offset = len(text[:call.start()].encode())
                node = tree.root_node.descendant_for_byte_range(offset, offset + 1)
                condition = " && ".join(_guards(node))
                yield {"field": name, "property": configured[name], "method": method,
                       "contract": contract["id"], "http_method": contract["endpoints"][0]["method"],
                       "guard": condition or None,
                       "variable": var, "validator": validator, **_location(source, text, call)}


def analyze_interactions(results, catalog: MicroserviceCatalog, environment, request=None, reference=None):
    available = {r["service_id"]: r for r in results if r.get("source_snapshot_status") == "VERIFIED"}
    queues, callbacks, calls = [], [], []
    database_names = {}
    java = {}
    for service in catalog.services:
        sid = service.service_id
        if sid not in available or environment not in service.environments:
            continue
        props, _, origins = _load_environment_properties(service, environment, catalog)
        # Retain only the logical database name. JDBC connection strings can contain secrets.
        database = re.search(r"(?i);databaseName=([a-z0-9_-]+)(?:;|$)", props.get("spring.datasource.url", ""))
        if database:
            database_names[sid] = database[1]
        sources = [(path, body) for path, body in _sources(service)
                   if any(marker in body for marker in ("@RabbitListener", "convertAndSend", "@Value",
                                                        "record ", "Controller", "Client"))]
        broker = (props.get("spring.rabbitmq.host"), props.get("spring.rabbitmq.port", "5672"),
                  props.get("spring.rabbitmq.virtual-host", "/"), props.get("spring.rabbitmq.addresses"))
        queues.extend(_queue_inventory(service, props, sources, broker))
        if request is not None:
            java.update({(sid, source): text for source, text in sources})
        graph = available[sid]["java_graph"]
        dynamic = [(m["class"], m) for m in graph["methods"]
                   if m["id"] in graph["feign_method_ids"] and m["endpoints"]
                   and re.search(r'\b(?:java\.net\.)?URI\s+\w+', m["parameters"])]
        records = {}
        if dynamic:
            for _, body in sources:
                for name, fields in re.findall(r"record\s+(\w+)\s*\(([^()]*)\)", body):
                    records[name] = re.findall(r"\bString\s+(\w+)", fields)
        for source, text in sources:
            for client in available[sid]["resolved_feign_clients"]:
                interface = client["interface"]
                for receiver in re.findall(rf'\b{re.escape(interface)}\s+(\w+)\s*;', text):
                    for call in re.finditer(rf'\b{receiver}\.(\w+)\s*\(', text):
                        targets = [m for m in graph["methods"] if m["qualified_class"] == client["qualified_interface"]
                                   and m["name"] == call[1] and m["id"] in graph["feign_method_ids"]]
                        if len(targets) == 1 and not any(m == targets[0] for _, m in dynamic):
                            calls.append({"service": sid, "method_id": targets[0]["id"],
                                          **_location(source, text, call)})
            if not dynamic:
                continue
            for site in _callback_sites(source, text, dynamic, records):
                key = site["property"]
                expression = props.get(key, "")
                match = re.fullmatch(r'\$\{clients\.([\w-]+)\.url\}(/[^?#]*)', expression)
                site.update(service=sid, resolution="UNRESOLVED", decision="NOT_EVALUATED",
                            config_source=origins[key].name if key in origins else None)
                callbacks.append(site)
                if not match:
                    continue
                target, path = match.groups()
                url = props.get(f"clients.{target}.url", "")
                site.update(target=target, path=path, _configured=url + path)
                if target not in available or not url.startswith(("http://", "https://")):
                    continue
                try:
                    parsed = urlsplit(url)
                    port = parsed.port
                except ValueError:
                    continue
                if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                    continue
                if parsed.hostname in {"localhost", "127.0.0.1"}:
                    target_config, _, _ = _load_environment_properties(
                        next(s for s in catalog.services if s.service_id == target), environment, catalog)
                    if str(port) != target_config.get("server.port"):
                        site["resolution"] = "PORT_CONFLICT"
                        continue
                elif parsed.hostname.endswith(".example.invalid") and parsed.hostname != (
                    available[target]["display_name"].lower() + "-" + environment + ".example.invalid"
                ):
                    site["resolution"] = "HOST_CONFLICT"
                    continue
                elif not parsed.hostname.endswith(".example.invalid"):
                    aliases = next(s for s in catalog.services if s.service_id == target)
                    if parsed.hostname.split(".")[0] not in {target, aliases.display_name.lower(), *aliases.aliases}:
                        site["resolution"] = "UNVERIFIED_HOST"
                        continue
                target_graph = available[target]["java_graph"]
                candidates = [m for m in target_graph["methods"] if m["entrypoint"]
                              and any(e["method"] == site["http_method"] and e["path"] == path
                                      for e in m["endpoints"])]
                if len(candidates) == 1:
                    site.update(resolution="MATCHED", target_method=candidates[0]["id"],
                                target_source=candidates[0]["source"], target_line=candidates[0]["line"])
                elif candidates:
                    site["resolution"] = "AMBIGUOUS"

    for item in queues:
        item["peers"] = sorted({q["service"] for q in queues if item["queue"] and
                                q["queue"] == item["queue"] and q["role"] != item["role"]
                                and item["_broker"] == q["_broker"] and any(item["_broker"][::3])
                                and not any("${" in str(v) for v in (*item["_broker"], item["queue"]))})
    for item in queues:
        del item["_broker"]
        item["resolution"] = "MATCHED" if item["peers"] else "NO_PEER_IN_SCOPE" if item["queue"] else "UNRESOLVED_QUEUE"
    trace = []
    outcome = "NO_REQUEST"
    if request is not None:
        outcome = "UNSUPPORTED_RULE"
        if callbacks and find_spec("as_is_analyzer.transfer_flow") is not None:
            from .transfer_flow import evaluate_callbacks
            outcome = evaluate_callbacks(callbacks, java, request, reference, trace)
    for site in callbacks:
        site.pop("_configured", None)
        if site["guard"]:
            site["guard"] = re.sub(r'"(?:[^"\\]|\\.)*"', '"…"', site["guard"])
    return {"environment": environment, "static_calls": calls, "callbacks": callbacks,
            "database_names": database_names,
            "assumptions": ["prior_decision_accepted", "synthetic_lookup_responses", "dependencies_available"]
                           if request is not None and outcome != "UNSUPPORTED_RULE" else [],
            "queues": queues, "scenario": outcome, "java_conditions": trace, "evidence_status": "INFERRED"}


def analyze_catalog(catalog, environment, request=None, reference=None, *, core_decision="ACCEPTED", entrypoint=None):
    from as_is_analyzer.case_runner import _analyze_service, _resolve_feign_routes, _verified_source_fingerprint
    from as_is_analyzer.feign_resolution import resolve_feign_clients

    if request is not None and not isinstance(request, dict):
        raise ValueError("Expected a JSON request object")
    results = []
    for service in catalog.services:
        if environment not in service.environments:
            raise ValueError(f"Unknown environment for {service.service_id}")
        fingerprint = _verified_source_fingerprint(service.repository_path)
        result = _analyze_service(service, environment=environment, catalog=catalog)
        graph = result["java_graph"]
        clients = [dict(client, methods=[m for m in graph["methods"]
                                         if m["qualified_class"] == client["qualified_interface"]])
                   for client in graph["feign_clients"]]
        if not fingerprint:
            raise ValueError(f"Unverified sources for {service.service_id}")
        result["source_snapshot_status"] = "VERIFIED"
        result["source_fingerprint"] = fingerprint
        result["resolved_feign_clients"] = resolve_feign_clients(service.service_id, environment, clients, catalog)
        results.append(result)
    report = analyze_interactions(results, catalog, environment, request, reference)
    report["spring"] = {}
    for result in results:
        graph = result["java_graph"]
        report["spring"][result["service_id"]] = {
            "profiles": graph.get("spring_profiles"),
            "profile_source": graph.get("spring_profile_source"),
            "bindings": graph.get("spring_bindings", []),
        }
    for service, result in zip(catalog.services, results):
        if result["source_fingerprint"] != _verified_source_fingerprint(service.repository_path):
            raise ValueError(f"Sources changed for {service.service_id}")
    edges, unresolved = _resolve_feign_routes(results)
    used = {(c["service"], c["method_id"]) for c in report["static_calls"]}
    for edge in edges:
        edge["call_site_found"] = (edge["source_service_id"], edge["source_method_id"]) in used
    for item in unresolved:
        service = next(r for r in results if r["service_id"] == item["source_service_id"])
        contracts = [c for c in service["resolved_feign_clients"] if c["client_name"] == item["client_name"]]
        item["call_site_found"] = any((item["source_service_id"], e["method_id"]) in used
                                      for client in contracts for e in client["endpoints"])
        if len(contracts) == 1:
            item["url_property"] = contracts[0]["url_property"]
            item["config_source"] = contracts[0]["url_config_source"]
            item["routes"] = [e["path"] for e in contracts[0]["endpoints"]]
    report.update(feign_edges=edges, unresolved_feign=unresolved)
    if request is not None and find_spec("as_is_analyzer.transfer_flow") is not None:
        from .transfer_flow import matches_sample, reconstruct_transfer
        if matches_sample(request):
            report["transfer_flow"] = reconstruct_transfer(results, report, core_decision, target=entrypoint)
    return report
