"""Local, single-snapshot evidence index for interaction and normalized trace reports."""
import hashlib
import json
import sqlite3
from contextlib import closing
from functools import wraps
from pathlib import Path

from .toon.codec import decode_toon, encode_toon

SCOPES = ("service", "endpoint", "flow", "symbol", "artifact", "trace", "environment", "revision", "kind")
SCHEMA = """
CREATE TABLE payload(hash TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE evidence(id TEXT PRIMARY KEY, position INTEGER UNIQUE, origin TEXT UNIQUE,
                      hash TEXT REFERENCES payload(hash));
CREATE TABLE scope(key TEXT, value TEXT, id TEXT REFERENCES evidence(id),
                   PRIMARY KEY(key,value,id)) WITHOUT ROWID;
CREATE TABLE metadata(snapshot TEXT);
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fragments(report):
    """Keep occurrences distinct. Repeated views of steps and queues use the original rows."""
    for i, item in enumerate(report.get("case_graph", [])):
        yield f"case_graph/{i}", item["kind"], item, {"flow": "case"}
    flow = report.get("transfer_flow")
    if flow:
        summary = {k: flow[k] for k in (
            "entry", "status", "profiles", "assumptions", "core_assumption", "evidence_status"
        ) if k in flow}
        summary["external_boundaries"] = [f"transfer_flow/steps/{flow['steps'].index(item)}"
                                          for item in flow.get("external_boundaries", [])]
        summary["publishers_outside_path"] = [f"queues/{report['queues'].index(item)}"
                                              for item in flow.get("publishers_outside_path", [])]
        yield "transfer_flow", "summary", summary, {"flow": "transfer", "endpoint": flow["entry"]}
        for section in ("steps", "async_links", "callback_decisions", "pending"):
            for i, row in enumerate(flow.get(section, [])):
                yield f"transfer_flow/{section}/{i}", section, row, {"flow": "transfer"}
        owners = {site["service"] for site in report.get("callbacks", [])}
        context = {"flow": "transfer"}
        if len(owners) == 1:
            context["service"] = next(iter(owners))
        for i, row in enumerate(report.get("java_conditions", [])):
            yield f"java_conditions/{i}", "condition", row, context
    for section in ("static_calls", "callbacks", "queues", "feign_edges", "unresolved_feign"):
        for i, row in enumerate(report.get(section, [])):
            extra = {}
            if flow and section == "queues" and row in flow.get("publishers_outside_path", []):
                extra["flow"] = "transfer"
            yield f"{section}/{i}", section, row, extra
    for service, settings in sorted(report.get("spring", {}).items()):
        yield f"spring/{service}", "spring", settings, {"service": service}
    for i, group in enumerate(report.get("traces", report.get("dynatrace_traces", []))):
        for j, row in enumerate(group["records"]):
            # Trace contents may include personal data. Retain only technical identifiers.
            technical = {k: row[k] for k in ("service", "trace_id", "dynatrace_trace_id", "span_id",
                         "dynatrace_span_id", "parent_span_id", "dynatrace_parent_span_id",
                         "application_trace_id", "application_span_id", "source_sha256", "record_kind", "source_row", "operation") if k in row}
            yield f"traces/{i}/records/{j}", "trace_record", technical, {"trace": group["trace_id"]}


def scopes(row):
    fields = {
        "service": ("service", "consumer", "source_service_id"),
        "symbol": ("method", "method_id", "source_method_id", "target_method_id", "target_method", "implementation"),
        "artifact": ("source", "mapping_source", "config_source", "table", "queue"),
        "endpoint": ("path", "operation"),
        "trace": ("trace_id", "dynatrace_trace_id"),
    }
    for key, names in fields.items():
        for name in names:
            value = row.get(name)
            if isinstance(value, str) and value:
                yield key, value


def database_errors(function):
    @wraps(function)
    def run(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except sqlite3.Error as exc:
            raise ValueError(f"Evidence index: {exc}") from exc
    return run


@database_errors
def build_index(report, path: Path, revision=None):
    """Replace a complete snapshot transactionally, including all its secondary keys."""
    if not isinstance(report, dict):
        raise ValueError("Expected a report object")
    snapshot = digest(canonical(["evidence-v1", report, revision]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='metadata'").fetchone():
            if db.execute("PRAGMA application_id").fetchone()[0] != 0x45564934:
                raise ValueError("Not an evidence index")
            for table in ("scope", "evidence", "payload", "metadata"):
                db.execute(f"DELETE FROM {table}")
        else:
            for statement in SCHEMA.strip().rstrip(";").split(";"):
                db.execute(statement)
            db.execute("PRAGMA application_id=0x45564934")
        db.execute("INSERT INTO metadata VALUES (?)", (snapshot,))
        count = 0
        for count, (origin, section, row, extra) in enumerate(fragments(report), 1):
            body = canonical(row)
            fingerprint = digest(body)
            uid = digest(canonical([snapshot, origin]))
            db.execute("INSERT OR IGNORE INTO payload VALUES (?,?)", (fingerprint, body))
            db.execute("INSERT INTO evidence VALUES (?,?,?,?)", (uid, count, origin, fingerprint))
            labels = {"environment": report.get("environment"), "revision": revision,
                      "kind": row.get("kind", section), **extra}
            keys = set(scopes(row)) | {(k, v) for k, v in labels.items() if v}
            db.executemany("INSERT INTO scope VALUES (?,?,?)", [(k, v, uid) for k, v in keys])
        if not count:
            raise ValueError("No supported evidence found")
    return snapshot


@database_errors
def query(path: Path, *, evidence_id=None, limit=50, max_chars=24000, offset=0, snapshot=None, **filters):
    """Intersect exact scopes and serialize only complete occurrences in extraction order."""
    if limit < 1 or max_chars < 1 or offset < 0 or filters.keys() - set(SCOPES):
        raise ValueError("Invalid scope or page limits")
    predicates = []
    params = []
    if evidence_id is not None:
        predicates.append("e.id=?")
        params.append(evidence_id)
    for key, value in filters.items():
        predicates.append("e.id IN (SELECT id FROM scope WHERE key=? AND value=?)")
        params.extend([key, value])
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA application_id").fetchone()[0] != 0x45564934:
            raise ValueError("Not an evidence index")
        current, = db.execute("SELECT snapshot FROM metadata").fetchone()
        if snapshot is not None and snapshot != current:
            raise ValueError("Index snapshot changed")
        total, = db.execute("SELECT count(*) FROM evidence e" + where, params).fetchone()
        if offset > total:
            raise ValueError("Offset beyond result set")
        cursor = db.execute("SELECT e.id,e.origin,p.body FROM evidence e JOIN payload p ON e.hash=p.hash"
                            + where + " ORDER BY e.position LIMIT ? OFFSET ?", [*params, limit, offset])
        entries = []
        for uid, origin, body in cursor:
            entries.append({"id": uid, "origin": origin, "data": json.loads(body)})
            if len(encode_toon(entries[-1])) > max_chars:
                break

    def page(size):
        remaining = total - offset - size
        return {"snapshot": current, "total": total, "offset": offset, "omitted": remaining,
                "next_offset": offset + size if remaining else None, "records": entries[:size]}

    # Measure the actual serialization, including indentation and pagination metadata.
    low = 1 if entries else 0
    high = len(entries)
    best = None
    while low <= high:
        size = (low + high) // 2
        package = page(size)
        encoded = encode_toon(package)
        if len(encoded) <= max_chars:
            best = encoded
            low = size + 1
        else:
            high = size - 1
    if best is None:
        raise ValueError("Increase max_chars to fit a complete record and its metadata")
    if canonical(decode_toon(best)) != canonical(page(high)):
        raise ValueError("TOON round trip changed evidence")
    return best


def compare_transfer(report, pages):
    """Rebuild the flow from decoded pages independently of the index writer."""
    pages = list(pages)
    rows = {}
    ids = set()
    offset = 0
    total = snapshot = None
    for encoded in pages:
        page = decode_toon(encoded)
        if snapshot is None:
            snapshot, total = page["snapshot"], page["total"]
        if (page["snapshot"], page["total"], page["offset"]) != (snapshot, total, offset):
            raise ValueError("Inconsistent pages")
        for item in page["records"]:
            origin = item["origin"]
            if item["id"] != digest(canonical([snapshot, origin])):
                raise ValueError("Invalid occurrence ID")
            if item["id"] in ids or origin in rows:
                raise ValueError("Duplicate reference")
            ids.add(item["id"])
            rows[origin] = item["data"]
            offset += 1
        if page["omitted"] != total - offset or page["next_offset"] != (offset if offset < total else None):
            raise ValueError("Invalid pagination")
    if offset != total or "transfer_flow" not in rows:
        raise ValueError("Incomplete flow")
    flow = dict(rows.pop("transfer_flow"))
    for section in ("external_boundaries", "publishers_outside_path"):
        flow[section] = [rows[key] for key in flow[section]]
    for section in ("steps", "async_links", "callback_decisions", "pending"):
        flow[section] = [row for key, row in rows.items() if key.startswith(f"transfer_flow/{section}/")]
    conditions = [row for key, row in rows.items() if key.startswith("java_conditions/")]
    if canonical(flow) != canonical(report["transfer_flow"]) or conditions != report.get("java_conditions", []):
        raise ValueError("Transfer evidence differs from extraction")
    return {"snapshot": snapshot, "references": offset, "steps": len(flow["steps"]),
            "conditions": len(conditions), "services": sorted({step["service"] for step in flow["steps"]}),
            "full_bytes": len(canonical(report).encode()), "package_bytes": sum(len(s.encode()) for s in pages)}
