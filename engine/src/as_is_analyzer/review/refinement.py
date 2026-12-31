"""Small, resumable handoffs between analyst, modeler and reviewer."""
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..context.knowledge import canonical, checksum
from ..evidence_store import query
from ..toon.codec import decode_toon, encode_toon

MAX_ROUNDS = 3
SCOPES = {
    "java": {"method", "bean", "entry", "scope", "gap"},
    "rules": {"java_conditions", "callback_decisions"},
    "integration": {"feign", "callback", "external", "har", "response", "log", "gap"},
    "persistence": {"jpa"},
    "messaging": {"publish", "async_links", "queues", "gap"},
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Request(Contract):
    request: str = Field(pattern=r"^REF[0-9]{3}$")
    requested_by: Literal["modeler", "reviewer"]
    scope: Literal["java", "rules", "integration", "persistence", "messaging"]
    question: str = Field(min_length=5, max_length=500)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)
    status: Literal["PENDING"] = "PENDING"


class Result(Contract):
    request: str
    status: Literal["RESOLVED", "PARTIAL", "UNKNOWN"]
    finding: str = Field(min_length=1, max_length=900)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)
    limitations: str = Field(max_length=500)
    specialist: str | None = None

    @model_validator(mode="after")
    def explain_gap(self):
        if self.status != "RESOLVED" and not self.limitations:
            raise ValueError("Document the remaining uncertainty")
        return self


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    raw = encode_toon(data) if path.suffix == ".toon" else canonical(data) + "\n"
    if path.suffix == ".toon" and canonical(decode_toon(raw)) != canonical(data):
        raise ValueError("Lossy TOON serialization")
    temp = path.with_name("." + path.name + ".tmp")
    temp.write_bytes(raw.encode())
    temp.replace(path)


def read(path):
    if not path.is_file():
        raise ValueError(f"Missing case artifact: {path.name}")
    raw = path.read_text(encoding="utf-8")
    return decode_toon(raw) if path.suffix == ".toon" else json.loads(raw)


def page_records(index, scope):
    offset = 0
    snapshot = None
    while offset is not None:
        page = decode_toon(query(index, flow=scope, offset=offset, snapshot=snapshot, limit=30, max_chars=24000))
        snapshot = page["snapshot"]
        for item in page["records"]:
            yield snapshot, item
        offset = page["next_offset"]


def initialize(root, index, knowledge, flow, environment="local", revision=None, *, model_version=1):
    from ..context.knowledge import resolve

    if revision is not None and not knowledge:
        raise ValueError("Revision requires a knowledge repository")
    workbench = index == root / "evidence/index.sqlite" and (root / "manifest.json").is_file()
    scope = "case" if workbench else "transfer"
    if root.exists() and (not workbench or (root / "analysis/scope.json").exists() or (root / "modeling/candidate.toon").exists()):
        raise ValueError("Choose a fresh case directory")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,119}", flow):
        raise ValueError("Invalid flow ID")
    facts = {}
    allowed = ("service", "source", "line", "order", "path", "target", "operation", "table", "queue",
               "consumer", "delivery", "decision", "field", "result", "guard", "status", "entry", "resolution", "assumed_response", "publisher_order")
    allowed += ("source_sha256", "observation", "trace_id", "reason", "verb", "locator", "assumptions", "server_ref", "response_ref")
    if workbench:
        allowed += ("lane", "label", "node_type", "to_order", "protocol", "support_order", "support_orders", "unresolved", "note", "delivery", "trace_group")
    for snapshot, row in page_records(index, scope):
        data = row["data"]
        origin = row["origin"]
        kind = data.get("kind") or (origin.split("/")[1] if origin.startswith("transfer_flow/") else origin.split("/")[0])
        facts[row["id"]] = {"id": row["id"], "origin": origin, "kind": kind,
                            **{k: v for k, v in data.items() if k in allowed and v is not None}}
    first_origin = "case_graph/0" if workbench else "transfer_flow"
    if not facts or next(iter(facts.values()))["origin"] != first_origin:
        raise ValueError("Missing transfer evidence")
    services = sorted({f["service"] for f in facts.values() if "service" in f})
    selected = []
    if knowledge:
        telemetry = next(iter(facts.values())).get("status") == "SYNTHETIC_TRACE"
        pack = resolve(knowledge, flow=flow, environment=environment, revision=revision,
                       kinds=["service", "api", "flow", "callback"] if not telemetry else ["service", "api", "flow"], max_chars=18000, limit=40)
        if pack["truncated"]:
            raise ValueError("Narrow the knowledge selection before modeling")
        revision = pack["revision"]
        selected = pack["documents"]
        if not any(d["kind"] == "flow" and d["flow"] == flow for d in selected):
            raise ValueError("Knowledge does not match flow")
        if any(d["service"] and d["service"] not in services for d in selected):
            raise ValueError("Knowledge service outside the evidence scope")
        if any(d["kind"] == "flow" and not d["content"].startswith(next(iter(facts.values()))["entry"])
               for d in selected):
            raise ValueError("Entry differs from evidence")
        callback_refs = {f"{row['source']}:{row['line']}" for row in facts.values() if row["kind"] == "callback"}
        selected_refs = {ref for doc in selected if doc["kind"] == "callback" for ref in doc["references"]}
        if selected_refs != callback_refs:
            raise ValueError("Callback scope differs from evidence")
    root.mkdir(parents=True, exist_ok=workbench)
    inventory = {"snapshot": snapshot, "origins": {k: f["origin"] for k, f in facts.items()}}
    if workbench:
        from .workspace import source_hashes
        inventory["files"] = source_hashes(root)
    write(root / "evidence/evidence-index.json", inventory)
    write(root / "analysis/findings.toon", list(facts.values()))
    write(root / "analysis/knowledge.json", selected)
    extra = {"model_version": model_version} if workbench else {}
    write(root / ("analysis/scope.json" if workbench else "manifest.json"), {**extra, "flow": flow, "environment": environment, "revision": revision,
                                    "services": services, "snapshot": snapshot, "scope": scope,
                                    "projection_sha256": checksum(facts), "knowledge_sha256": checksum(selected)})
    write(root / "refinements/requests.toon", [])
    consolidate(root)
    return {"status": "DRAFT", "services": services, "findings": len(facts), "profiles": len(selected)}


def inputs(root):
    scope = root / "analysis/scope.json"
    manifest = read(scope if scope.exists() else root / "manifest.json")
    inventory = read(root / "evidence/evidence-index.json")
    findings = read(root / "analysis/findings.toon")
    facts = {fact["id"]: fact for fact in findings}
    if (inventory["snapshot"] != manifest["snapshot"] or checksum(facts) != manifest["projection_sha256"]
            or checksum(read(root / "analysis/knowledge.json")) != manifest["knowledge_sha256"]
            or len(facts) != len(findings)
            or inventory["origins"] != {k: f["origin"] for k, f in facts.items()}):
        raise ValueError("Changed evidence or knowledge")
    if (root / "evidence/index.sqlite").exists() and manifest["scope"] != "case":
        raise ValueError("V2 case context is missing")
    if manifest["scope"] == "case":
        from .workspace import verify_sources
        verify_sources(root, manifest, facts)
    return manifest, facts


def validate_references(req, answer, facts):
    ids = set(req.evidence_ids)
    if answer:
        if not ids.intersection(answer.evidence_ids) or answer.specialist not in (None, req.scope):
            raise ValueError("Answer must address the request and scope")
        ids.update(answer.evidence_ids)
    if not all(uid in facts and facts[uid]["kind"] in SCOPES[req.scope] for uid in ids):
        raise ValueError("Invalid scope or evidence IDs")


def history(root):
    pairs = []
    _, facts = inputs(root)
    for i, item in enumerate(read(root / "refinements/requests.toon"), 1):
        req = Request.model_validate(item)
        if req.request != f"REF{i:03}" or i > MAX_ROUNDS:
            raise ValueError("Invalid refinement sequence")
        path = root / "refinements/results" / f"{req.request}.toon"
        result = Result.model_validate(read(path)) if path.exists() else None
        if result and result.request != req.request:
            raise ValueError("Mismatched result")
        validate_references(req, result, facts)
        if any(prior.scope == req.scope and set(prior.evidence_ids) == set(req.evidence_ids) for prior, _ in pairs):
            raise ValueError("Repeated scope without progress")
        pairs.append((req, result))
    return pairs


def summary(root):
    manifest, facts = inputs(root)
    rows = []
    lines = [f"# {manifest['flow']} · {manifest['environment']}", "Servicios: " + ", ".join(manifest["services"]),
             "Ruta inferida por análisis estático. La entrega asíncrona requiere evidencia de ejecución."]
    if manifest["scope"] == "case":
        lines[-1] = "Alcance: " + next(iter(facts.values()))["label"] + ". Los mensajes reconstruidos por código son posibilidades, no entregas."
    for req, answer in history(root):
        status = answer.status if answer else "PENDING"
        rows.append({"request": req.request, "status": status, "question": req.question,
                     "escalated": status in {"PARTIAL", "UNKNOWN"}})
        lines.append(f"\n## {req.request} · {status}\n{req.question}")
        if answer:
            lines.append(f"{answer.finding}\n{answer.limitations}\n" + ", ".join(answer.evidence_ids))
    return rows, "\n".join(lines) + "\n"


def consolidate(root):
    rows, content = summary(root)
    write(root / "analysis/questions.toon", rows)
    (root / "analysis/context.md").write_text(content, encoding="utf-8")
    return rows


def editable(root):
    if (root / "modeling/candidate.toon.review.json").exists():
        raise ValueError("Review is frozen. Start a new case revision")


def request(root, requested_by, scope, question, evidence_ids):
    editable(root)
    _, facts = inputs(root)
    prior = history(root)
    if len(prior) >= MAX_ROUNDS or any(answer is None for _, answer in prior):
        raise ValueError("Pending refinement or round limit. Escalate to human review")
    req = Request(request=f"REF{len(prior)+1:03}", requested_by=requested_by, scope=scope,
                  question=question, evidence_ids=sorted(set(evidence_ids)))
    validate_references(req, None, facts)
    if any(old.scope == scope and set(old.evidence_ids) == set(req.evidence_ids) for old, _ in prior):
        raise ValueError("Repeated scope without new evidence. Escalate to human review")
    write(root / "refinements/requests.toon", [old.model_dump() for old, _ in prior] + [req.model_dump()])
    consolidate(root)
    return req.model_dump()


def respond(root, index, request_id, status, finding, evidence_ids, limitations="", specialist=None):
    editable(root)
    manifest, facts = inputs(root)
    pending = [req for req, answer in history(root) if not answer and req.request == request_id]
    if not pending:
        raise ValueError("Unknown or answered request")
    req = pending[0]
    result = Result(request=request_id, status=status, finding=finding, evidence_ids=sorted(set(evidence_ids)),
                    limitations=limitations, specialist=specialist)
    validate_references(req, result, facts)
    for uid in result.evidence_ids:
        rows = decode_toon(query(index, evidence_id=uid, snapshot=manifest["snapshot"], flow=manifest["scope"]))["records"]
        if len(rows) != 1 or rows[0]["origin"] != facts[uid]["origin"]:
            raise ValueError("Invalid evidence locator")
    write(root / "refinements/results" / f"{request_id}.toon", result.model_dump())
    consolidate(root)
    return result.model_dump()
