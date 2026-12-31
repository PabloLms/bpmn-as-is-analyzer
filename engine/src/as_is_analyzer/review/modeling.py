"""Deterministic modeler for a single inferred path and independent coverage checks."""
from collections import Counter
from typing import Literal

from pydantic import Field, model_validator

from ..models.process_v2 import ProcessModelV2
from .refinement import Contract, consolidate, editable, history, inputs, read, summary, write


class Coverage(Contract):
    evidence_id: str
    disposition: Literal["REPRESENTED", "GROUPED", "TECHNICAL", "EXCLUDED", "PENDING"]
    elements: list[str]
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def check_assignment(self):
        if bool(self.elements) != (self.disposition in {"REPRESENTED", "GROUPED", "TECHNICAL"}):
            raise ValueError("Invalid coverage assignment")
        return self


LABELS = {"inbound": "Recibir HTTP", "client": "Solicitar HTTP", "entry": "Recibir", "feign": "Invocar", "callback": "Solicitar callback",
          "external": "Consultar sistema externo", "jpa": "Persistencia", "publish": "Publicar"}
ARTIFACTS = {"jpa": "data", "publish": "message"}
TECHNICAL = {"method", "bean", "java_conditions", "callback_decisions"}


def project(manifest, facts, questions):
    """One participant represents the logical process. Services are technical owners."""
    if manifest["scope"] == "case":
        from .case_graph import project_graph
        return project_graph(manifest, facts, questions)
    if not facts or not any(f["kind"] == "entry" for f in facts.values()):
        raise ValueError("Missing entry evidence")
    coverage, artifacts, nodes, links, evidence = [], [], [], [], []
    pending = {uid for req, result in questions if not result or result.status != "RESOLVED"
               for uid in req.evidence_ids}
    linked_publishers = {fact["publisher_order"] for fact in facts.values()
                         if fact["kind"] == "async_links" and "publisher_order" in fact}
    summary = next(f for f in facts.values() if f["origin"] == "transfer_flow")
    observed_path = summary.get("status") == "SYNTHETIC_TRACE"
    def node(uid, name, kind, eid):
        if nodes:
            links.append({"id": f"S{len(links)+1}", "source_id": nodes[-1]["id"], "target_id": uid,
                          "evidence_ids": [nodes[-1]["evidence_ids"][0], eid]})
        nodes.append({"id": uid, "participant_id": "Process", "name": name, "type": kind,
                      "evidence_ids": [eid], "artifact_ids": []})
    node("Start", "Inicio de la solicitud", "start", summary["id"])
    owner = next((f["service"] for f in facts.values() if f["kind"] == "callback"), None)
    last_by_service = {}
    by_field = {}
    rules_target = None
    for fact in facts.values():
        uid, kind = fact["id"], fact["kind"]
        service = fact.get("service")
        reason = "Paso inferido de la ruta seleccionada"
        destination = []
        if kind == "transfer_flow":
            disposition, destination = "GROUPED", ["Start", "End"]
            reason = "Alcance y límites de esta variante"
        elif kind in LABELS:
            label = fact.get("path") or fact.get("queue") or fact.get("table") or kind
            name = f"{LABELS[kind]} · {service} · {label}"
            if kind in ARTIFACTS:
                aid = f"A{fact['order']}"
                artifacts.append({"id": aid, "type": ARTIFACTS[kind], "name": name,
                                  "service_id": service, "evidence_ids": [uid]})
                nodes[-1]["artifact_ids"].append(aid)
                disposition, destination = "TECHNICAL", [aid]
                reason = "Detalle técnico asociado a la actividad"
            else:
                node(f"N{fact['order']}", name, "serviceTask", uid)
                last_by_service[service] = nodes[-1]
                if kind in {"callback", "feign"}:
                    last_by_service[fact["target"]] = nodes[-1]
                if kind == "feign" and fact.get("target") == owner:
                    rules_target = nodes[-1]
                if kind == "callback":
                    by_field[fact["field"]] = nodes[-1]
                disposition, destination = "REPRESENTED", [nodes[-1]["id"]]
        elif kind in TECHNICAL:
            if kind == "callback_decisions" and fact["field"] not in by_field:
                disposition, reason = "EXCLUDED", "Callback fuera de la ruta evaluada: " + fact["decision"]
            else:
                target = by_field.get(fact.get("field")) or last_by_service.get(service)
                if not target:
                    target = rules_target or nodes[1]
                target["evidence_ids"].append(uid)
                disposition, destination = "GROUPED", [target["id"]]
                reason = "Soporte técnico de la ruta, sin actividad independiente"
        elif kind == "queues":
            disposition, reason = "EXCLUDED", "Publicador fuera del recorrido seleccionado"
        else:
            disposition, reason = "PENDING", "Falta evidencia para confirmar el efecto o la entrega"
        if kind == "publish" and fact.get("resolution") == "MATCHED" and fact["order"] not in linked_publishers:
            disposition, destination = "PENDING", []
            reason = "Publicación sin evidencia del consumidor. Confirmar destino y recepción."
        if kind == "unknown_delivery":
            disposition, destination = "PENDING", []
            reason = "Publicación observada sin entrega confirmada"
        if uid in pending:
            disposition, destination, reason = "PENDING", [], "Pregunta escalada al revisor humano"
        coverage.append(Coverage(evidence_id=uid, disposition=disposition, elements=destination, reason=reason))
        observed = fact.get("observation") == "DYNATRACE_SYNTHETIC"
        if observed and not observed_path:
            raise ValueError("Telemetry cannot silently change a code-only projection")
        if observed and not fact.get("source_sha256"):
            raise ValueError("Missing telemetry fingerprint")
        origin = fact["origin"]
        if fact.get("source") and fact.get("line"):
            origin += f" · {fact.get('service', '')}/{fact['source']}:{fact['line']}"
        if observed:
            origin += f" · sha256={fact['source_sha256']}"
        evidence.append({"id": uid, "source": origin, "status": "OBSERVED" if observed else "INFERRED"})
    node("End", "Fin de la ruta analizada", "end", summary["id"])
    state = "PARTIAL" if any(c.disposition == "PENDING" for c in coverage) else "COMPLETE"
    model = ProcessModelV2(schema_version=2, id="case7_" + manifest["flow"], name=manifest["flow"],
        description=("Eventos sintéticos Dynatrace. Orden temporal inferido. Entrega sin confirmar."
                     if observed_path else "Proyección técnica de una ruta inferida. La entrega en cola requiere confirmación."),
        participants=[{"id": "Process", "name": manifest["flow"]}], nodes=nodes, sequence_flows=links,
        message_flows=[], evidence=evidence, artifacts=artifacts, coverage=state)
    return model, [item.model_dump() for item in coverage]


def rule_rows(facts):
    return [{"evidence_id": f["id"], "line": f["line"], "result": f["result"]}
            for f in facts.values() if f["kind"] == "java_conditions"]


def build_projection(root, manifest, facts):
    candidate, ledger = project(manifest, facts, history(root))
    if manifest["scope"] == "case":
        from .workspace import apply_suggestions
        candidate = apply_suggestions(root, candidate, facts)
    return candidate, ledger


def model_case(root):
    editable(root)
    manifest, facts = inputs(root)
    questions = consolidate(root)
    candidate, coverage = build_projection(root, manifest, facts)
    write(root / "analysis/rules.toon", rule_rows(facts))
    write(root / "analysis/coverage.toon", coverage)
    write(root / "modeling/candidate.toon", candidate.model_dump(mode="json", exclude_none=True))
    write(root / "analysis/technical-artifacts.toon", [a.model_dump(exclude_none=True) for a in candidate.artifacts])
    return {"status": "DRAFT", "coverage": candidate.coverage, "counts": dict(Counter(
        item["disposition"] for item in coverage)), "questions": len(questions)}


def validate_case(root):
    manifest, facts = inputs(root)
    questions, context = summary(root)
    if (read(root / "analysis/questions.toon") != questions or
            (root / "analysis/context.md").read_text(encoding="utf-8") != context):
        raise ValueError("Inconsistent analyst context")
    model = ProcessModelV2.model_validate(read(root / "modeling/candidate.toon"))
    if read(root / "analysis/rules.toon") != rule_rows(facts):
        raise ValueError("Stale technical conditions")
    if read(root / "analysis/technical-artifacts.toon") != [a.model_dump(exclude_none=True) for a in model.artifacts]:
        raise ValueError("Stale technical artifacts")
    actual = [Coverage.model_validate(item) for item in read(root / "analysis/coverage.toon")]
    if Counter(c.evidence_id for c in actual) != Counter(facts.keys()):
        raise ValueError("Missing, duplicate or unknown coverage references")
    evidence = {e.id: e for e in model.evidence}
    if set(evidence) != set(facts):
        raise ValueError("Evidence inventory mismatch or unsupported assertion")
    support = {t.id: t.evidence_ids for t in (*model.nodes, *model.artifacts)}
    attached = {uid for node in model.nodes for uid in node.artifact_ids}
    for item in actual:
        if any(item.evidence_id not in support.get(key, ()) for key in item.elements):
            raise ValueError("Coverage does not cite a supported element")
        if item.disposition == "TECHNICAL" and not set(item.elements) <= attached:
            raise ValueError("Unattached detail")
    expected, ledger = build_projection(root, manifest, facts)
    if actual != [Coverage.model_validate(item) for item in ledger] or model.coverage != expected.coverage:
        raise ValueError("Stale coverage. Rebuild the candidate")
    if model != expected:
        raise ValueError("Candidate differs from scoped findings. Refine and rebuild")
    return model, dict(Counter(c.disposition for c in actual))
