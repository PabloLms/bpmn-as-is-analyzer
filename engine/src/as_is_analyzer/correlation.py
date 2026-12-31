"""Source-backed correlations. Application and native identifiers occupy separate namespaces."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json


def reference(record):
    return {"source_file": record.source_file, "source_row": record.source_row,
            "sha256": record.source_sha256}


def families(record):
    # Older exports also expose the native IDs as fallbacks in trace_id and span_id.
    app_trace = getattr(record, "application_trace_id", record.trace_id)
    app_span = getattr(record, "application_span_id", record.span_id)
    return {"application": (app_trace, app_span, record.parent_span_id),
            "dynatrace": (record.dynatrace_trace_id, record.dynatrace_span_id, record.dynatrace_parent_span_id)}


def instant(record):
    if not record.timestamp:
        return None
    try:
        value = datetime.fromisoformat(record.timestamp.replace("Z", "+00:00"))
        if value.tzinfo:
            return value.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def order(record):
    moment = instant(record)
    return (moment is None, moment, record.source_file, record.source_row or 0)


def partition(records):
    """Deduplicate repeated imports or identical events with an explicit producer ID."""
    seen = {}
    copies = []
    retained = []
    for record in sorted(records, key=order):
        key = None
        if record.event_id:
            identity = record._event_hash
            if not identity:
                body = record.model_dump(mode="json", exclude={"source_row", "source_file", "source_sha256"})
                identity = json.dumps(body, sort_keys=True, ensure_ascii=False)
            key = ("event", record.service, record.event_id, identity)
        elif record.source_sha256 and record.source_row is not None:
            key = ("origin", record.source_sha256, record.source_row)
        if key is not None and key in seen:
            copies.append({"original": reference(seen[key]), "copy": reference(record), "basis": key[0]})
            continue
        if key is not None:
            seen[key] = record
        retained.append(record)
    return retained, copies


def keys(record):
    event = record.event
    if not (event.get("client") and event.get("method")):
        return
    for family, (trace, span, _) in families(record).items():
        if trace and span:
            yield family, trace, span, event["client"], event["method"]


def compatible(left, right):
    if left.service and right.service and left.service != right.service:
        return False
    if left.request_id and right.request_id and left.request_id != right.request_id:
        return False
    if left.attempt is not None and right.attempt is not None and left.attempt != right.attempt:
        return False
    for family, values in families(left).items():
        other = families(right)[family]
        if any(a and b and a != b for a, b in zip(values[:2], other[:2])):
            return False
    return True


def pair_events(records, *, include_details=False):
    """Never resolve collisions by taking the most recent call or by file name."""
    requests = defaultdict(list)
    active = {}
    assignments = []
    unresolved = []
    ordered = sorted(records, key=order)
    for record in ordered:
        if record.event.get("kind") == "feign_request":
            uid = len(active)
            active[uid] = record
            for key in keys(record):
                requests[key].append(uid)
    responses = {}
    blocked = set()
    for record in ordered:
        kind = record.event.get("kind")
        if kind == "feign_request":
            assignments.append((record, record))
            continue
        if kind not in {"feign_response", "feign_body", "feign_body_end"} and not (include_details and kind == "feign_detail"):
            continue
        candidates = {uid for key in keys(record) for uid in requests[key] if compatible(active[uid], record)}
        possible = []
        for uid in sorted(candidates):
            start = active[uid]
            if instant(start) and instant(record) and instant(start) > instant(record):
                continue
            previous = responses.get(uid)
            if previous and kind == "feign_response":
                continue
            if previous and any(compatible(active[other], record) and instant(active[other]) and instant(previous)
                                and instant(active[other]) > instant(previous) for other in candidates):
                continue
            if record.event.get("direction") == "request" and previous:
                continue
            if record.event.get("direction") == "response" and not previous:
                continue
            possible.append(uid)
        if len(possible) != 1 or blocked.intersection(possible):
            if kind == "feign_response":
                blocked.update(possible)
            unresolved.append({"origin": reference(record), "kind": kind,
                               "status": "AMBIGUOUS" if possible else "ORPHAN",
                               "candidates": [reference(active[i]) for i in possible]})
            continue
        uid = possible[0]
        if kind == "feign_response":
            responses[uid] = record
        assignments.append((record, active[uid]))
    # Materialize request containers before attaching records from other files.
    assignments.sort(key=lambda pair: pair[0] is not pair[1])
    return assignments, unresolved


def correlation_report(records, exchanges):
    kept, duplicates = partition(records)
    _, unresolved = pair_events(kept)
    spans = defaultdict(list)
    for row in kept:
        for family, (trace, span, _) in families(row).items():
            if trace and span:
                spans[family, trace, span].append(reference(row))
    events = []
    attempts = defaultdict(lambda: defaultdict(list))
    counts = Counter()
    repeated = Counter()
    timestamps = Counter()
    for row in kept:
        parents = []
        if instant(row):
            timestamps[instant(row)] += 1
        if row.event.get("kind") == "feign_request":
            app, native = families(row).values()
            if row.request_id and row.attempt is not None and (app[0] or native[0]):
                scope = (row.service, app[0], native[0], row.request_id, row.event.get("client"),
                         row.event.get("method"), row.event.get("route"))
                attempts[scope][row.attempt].append(reference(row))
            repeated[(row.service, *families(row)["application"][:2], *families(row)["dynatrace"][:2],
                      row.event.get("client"), row.event.get("method"), row.event.get("route"))] += 1
        for family, (trace, span, parent) in families(row).items():
            if not any((trace, span, parent)):
                continue
            refs = spans.get((family, trace, parent), [])
            if not parent:
                status = "UNKNOWN"
            elif not trace or not refs:
                status = "ORPHAN"
            elif span == parent:
                status = "SELF_REFERENCE"
            else:
                status = "EXPLICIT_PARENT"
            parents.append({"family": family, "trace": trace, "span": span, "parent": parent,
                            "status": status, "evidence": refs})
            counts[status] += 1
        events.append({"origin": reference(row), "service": row.service, "timestamp": row.timestamp,
                       "kind": row.event.get("kind", row.record_kind), "families": parents})
    retries = [
        [{"attempt": number, "origins": origins} for number, origins in sorted(group.items())]
        for group in attempts.values() if len(group) > 1
    ]
    links = []
    for exchange in exchanges:
        linked = bool(exchange["response"]["references"])
        links.append({"id": exchange["id"], "status": "INFERRED" if linked else "UNANSWERED",
                      "matched_families": exchange.get("matched_families", []),
                      "attempt": exchange.get("attempt"),
                      "request": exchange["request"]["references"], "response": exchange["response"]["references"]})
    return {"summary": {"rows": len(records), "retained": len(kept), "retry_groups": len(retries),
                        "same_time_excess": sum(n - 1 for n in timestamps.values()),
                        "repeated_requests": sum(n - 1 for n in repeated.values()), "duplicates": len(duplicates),
                        "parent_counts": dict(counts), "feign": dict(Counter(link["status"] for link in links)),
                        "unresolved": dict(Counter(item["status"] for item in unresolved))},
            "events": events, "retries": retries, "duplicates": duplicates, "exchanges": links, "unresolved": unresolved}
