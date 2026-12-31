"""Match observed application logs to static sites without exporting messages or templates."""
from collections import defaultdict
import json
import re

from ..correlation import families, instant
from .spring_dispatch import _annotations, _enabled


def active_method(owner, method, profiles):
    if owner is None:
        return False
    active = None if profiles is None else set(profiles)
    return all(_enabled(_annotations(node), active) is True for node in (owner, method))


def log_site(call, method_id, owner, level):
    """Read literal SLF4J templates and concatenations from a parsed Java invocation."""
    args = call.child_by_field_name("arguments")
    if not args or not args.named_children or args.named_children[0].type not in {"string_literal", "binary_expression"}:
        return None
    parts = []

    def append(node):
        if node.type == "binary_expression" and node.child_by_field_name("operator").text == b"+":
            append(node.child_by_field_name("left"))
            append(node.child_by_field_name("right"))
        elif node.type == "string_literal":
            parts.append(json.loads(node.text.decode()))
        else:
            parts.append("{}")

    try:
        append(args.named_children[0])
    except (ValueError, UnicodeError):
        return None
    template = "".join(parts)
    if not template.strip() or "\\{}" in template or template.startswith("{}"):
        return None
    if args.named_children[0].type == "string_literal" and template.count("{}") > len(args.named_children) - 1:
        return None
    return dict(owner=owner, method_id=method_id, level=level.upper(), line=call.start_point.row + 1,
                fragments=template.split("{}"))


def matches_message(parts, message):
    # Anchored literal comparison. No log arguments are extracted or interpreted as regex.
    if len(parts) == 1:
        return message == parts[0]
    if not message.startswith(parts[0]) or not message.endswith(parts[-1]):
        return False
    cursor = len(parts[0])
    end = len(message) - len(parts[-1])
    for fragment in parts[1:-1]:
        at = message.find(fragment, cursor, end)
        if at < 0:
            return False
        cursor = at + len(fragment)
    return cursor <= end


def reachable_calls(graph):
    edges = defaultdict(set)
    for edge in graph["call_edges"]:
        if edge.get("spring_resolution") in {None, "FEIGN_PROXY"}:
            edges[edge["source_method"]].add(edge["target_method"])
    for binding in graph.get("spring_bindings", []):
        if binding["resolution"] in {"SELECTED", "FEIGN_PROXY"} and binding.get("target_method"):
            edges[binding["source_method"]].add(binding["target_method"])
    return edges


def correlated_context(record, request):
    left, right = families(record), families(request)
    shared = False
    for family, (trace, span, _) in left.items():
        other_trace, other_span, _ = right[family]
        if trace and other_trace and trace != other_trace:
            return False
        if family == "application" and span and other_span and span != other_span:
            return False
        if trace and span and (trace, span) == (other_trace, other_span):
            shared = True
    if (record.dynatrace_span_id and request.dynatrace_span_id and record.dynatrace_span_id != request.dynatrace_span_id
            and (not record.thread_name or record.thread_name != request.thread_name)):
        return False
    return shared and all(getattr(record, key) is None or getattr(request, key) is None
                          or getattr(record, key) == getattr(request, key) for key in ("request_id", "attempt"))


def confirmed_clients(exchanges):
    """Index only a unique contract with a catalog target resolved for this environment."""
    contracts = defaultdict(set)
    for exchange in exchanges:
        if (exchange.get("contract_status") != "CODE_CONFIRMED" or not exchange.get("configured_target_service_id")
                or exchange["request"].get("duplicate_candidate")):
            continue
        for ref in exchange["request"]["references"]:
            contracts[exchange["source_service_id"], ref["source_file"], ref["source_row"]].add(exchange["client_method_id"])
    return contracts


def entry_paths(edges, entry):
    seen, stack = set(), [entry]
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.add(current)
            stack.extend(edges[current])
    return seen


def resolve_logs(records, messages, components, services, routes, environment, sites_by_service, exchanges=()):
    """A unique site establishes provenance. Only a unique observed operation can receive support."""
    aliases = {item["component"].strip().casefold(): item["service_id"] for item in components}
    by_service = {s["service_id"]: s for s in services}
    if not any(r.event.get("kind") == "application_log" for r in records):
        return
    entries = defaultdict(set)
    for route in routes:
        if route["observation_source"] == "dynatrace_server_log":
            entries[route["service_id"], route["observation_source_file"], route["observation_source_row"]].add(route["method_id"])
    contracts = confirmed_clients(exchanges)
    requests = defaultdict(list)
    for record in records:
        if record.event.get("kind") in {"http_server_request", "feign_request"}:
            for family, (trace, span, _) in families(record).items():
                if trace and span:
                    requests[(record.service or "").strip().casefold(), family, trace, span].append(record)

    indexes = {}
    paths = {}
    for sid, service in by_service.items():
        graph = service["java_graph"]
        if not sites_by_service.get(sid):
            indexes[sid] = {}, {}, {}
            continue
        methods = {method["id"]: method for method in graph["methods"]}
        index = defaultdict(list)
        for site in sites_by_service.get(sid, []):
            index[site["owner"]].append(site)
            if "." in site["owner"]:
                index[site["owner"].rsplit(".", 1)[-1]].append(site)
        indexes[sid] = index, methods, reachable_calls(graph)

    for record in records:
        if record.event.get("kind") != "application_log":
            continue
        result = record.event["java_log"] = {"status": "UNRESOLVED_COMPONENT"}
        component = (record.service or "").strip().casefold()
        sid = aliases.get(component)
        if not sid or sid not in by_service:
            continue
        service = by_service[sid]
        graph = service["java_graph"]
        result.update(service_id=sid, environment=environment)
        if service["source_snapshot_status"] != "VERIFIED":
            result.update(status="UNVERIFIED_SOURCE")
            continue
        if graph.get("spring_profiles") is None or not environment:
            result.update(status="UNRESOLVED_PROFILE")
            continue
        result.update(profiles=graph["spring_profiles"], profile_source=graph["spring_profile_source"])
        if graph.get("parse_errors"):
            result.update(status="PARTIAL_PARSE")
            continue
        index, methods, edges = indexes[sid]
        logger = (record.logger_name or "").strip()
        message = messages.get((record.source_file, record.source_row))
        if not logger or not message:
            result.update(status="MISSING_LOG_METADATA")
            continue
        level = (record.log_level or "").strip().upper()
        candidates = [
            site for site in index.get(logger, [])
            if (not level or site["level"] == level) and matches_message(site["fragments"], message)
        ]
        result["candidate_count"] = len(candidates)
        if len(candidates) != 1:
            result.update(status="AMBIGUOUS_SITE" if candidates else "NO_SITE")
            continue
        site = candidates[0]
        result.update(status="SITE_ONLY", owner=site["owner"], method=site["method"], source=site["source"],
                      line=site["line"], level=site["level"], fingerprint=service["source_fingerprint"])
        if site["method_id"] not in methods:
            result.update(status="OUT_OF_SCOPE")
            continue
        matches = []
        peers = {}
        for family, (trace, span, _) in families(record).items():
            if trace and span:
                for request in requests.get((component, family, trace, span), []):
                    peers[id(request)] = request
        operations = [peer for peer in peers.values() if correlated_context(record, peer)]
        servers = [peer for peer in operations if peer.event["kind"] == "http_server_request"]
        # A diagnostic in a controller/service belongs to the inbound operation when
        # available. Without one, require a unique direct Feign call, never a nearby retry.
        for request in servers:
            route_ids = entries[sid, request.source_file, request.source_row]
            start, observed = instant(request), instant(record)
            if len(route_ids) != 1 or start is None or observed is None or start > observed:
                if len(route_ids) > 1 or len(servers) > 1:
                    result.update(status="AMBIGUOUS_OPERATION")
                matches = []
                break
            entry = next(iter(route_ids))
            if (sid, entry) not in paths:
                paths[sid, entry] = entry_paths(edges, entry)
            if site["method_id"] in paths[sid, entry]:
                matches.append(request)
        if not servers:
            for request in operations:
                if instant(request) is None or instant(record) is None:
                    continue
                selected = contracts.get((sid, request.source_file, request.source_row), set())
                if len(selected) == 1 and selected <= edges[site["method_id"]]:
                    matches.append(request)
        if len(matches) == 1 and matches[0].source_sha256 and matches[0].source_row is not None:
            target = matches[0]
            result.update(status="CORRELATED", target_sha256=target.source_sha256, target_row=target.source_row,
                          operation_kind=target.event["kind"])
        elif len(matches) > 1:
            result.update(status="AMBIGUOUS_OPERATION")
