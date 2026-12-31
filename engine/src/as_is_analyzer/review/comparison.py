"""Read-only comparison of coordinator output with the validated local draft."""
from dataclasses import dataclass, replace
from pathlib import Path
import re
import unicodedata

from .agent_case import MODEL, REPORT, package, render_report
from .modeling import project, validate_case
from .refinement import editable, history, inputs, read
from .workspace import (PROPOSAL, Handoff, Selection, apply_selection,
                        check_suggestions, draft_digest, fingerprint)

ROLES = {"analyst": "Analista", "modeler": "Modelador", "reviewer": "Revisor"}
CONFLICT = "Contradicción"
INVALID = "Referencia inválida"
HUMAN = "Criterio humano"
PARTIAL = "Precisar alcance"
SUPPORTED = "Con respaldo"


@dataclass(frozen=True)
class ReviewItem:
    key: str
    title: str
    text: str
    pending: bool
    status: str
    evidence: str
    current: str = ""
    decision: str = "Sin decidir"
    current_pending: bool | None = None

    @property
    def unchanged(self):
        return bool(self.current) and self.current == self.text and (
            not self.key.startswith("note:") or self.current_pending == self.pending
        )


def normalize(text):
    return "".join(x for x in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(x))


def correlated(flow, facts):
    """Only trust paired observations. A possible static message flow is insufficient."""
    observed = [facts[uid] for uid in flow.evidence_ids if facts[uid].get("status") == "OBSERVED"]
    for sent in observed:
        if not sent.get("to_order") or sent.get("trace_group") is None:
            continue
        for received in observed:
            if (received.get("order") != sent["to_order"]
                    or received.get("trace_group") != sent["trace_group"]):
                continue
            if (flow.protocol == "HTTP" and sent.get("verb") and sent.get("path")
                    and sent["verb"] == received.get("verb") and sent["path"] == received.get("path")):
                return sent, received
            if (sent.get("queue") and sent["queue"] == received.get("queue")
                    and received.get("delivery") == "OBSERVED"):
                return sent, received
    return None


# Spanish assertions about the technical receipt. Keep the inspected fragment short
# so a pending settlement in the next clause does not negate a confirmed receipt.
RECEIPT = r"\b(?:recepcion|recibo|entrega|consumo|correlacion)\b"
DENIAL = (
    r"\b(?:no (?:se )?(?:prueb\w*|demuestr\w*|confirm\w*|hay|consta|acredit\w*|observ\w*|se observo|recibio)"
    r"|sin|carece de|falta)\b"
)
DOUBT = (r"\b(?:no (?:(?:esta|fue|ha sido) )?(?:prob|confirm|observ|demostr)\w*"
         r"|pendiente\w*|sin confirmar)\b")


def denies_receipt(clause):
    if re.search(DENIAL + r"[^;.!?]{0,70}" + RECEIPT, clause):
        return True
    return bool(re.search(RECEIPT + r"[^;,.]{0,65}" + DOUBT, clause))


class Comparison:
    def __init__(self, folder: Path, raw: str):
        self.folder = folder
        editable(folder)
        self.before = self.signature()
        self.current, self.counts = validate_case(folder)
        scope, self.facts = inputs(folder)
        self.snapshot = draft_digest(folder, self.current.version)
        saved = (folder / PROPOSAL).read_text(encoding="utf-8") if (folder / PROPOSAL).is_file() else ""
        self.existing = Selection.model_validate_json(saved) if saved else None
        # Allow reopening a previously filtered local selection, including omitted sections.
        if self.existing and raw.strip() == saved.strip():
            self.proposal = self.existing
        else:
            self.proposal = Handoff.model_validate_json(raw)
        if self.proposal.snapshot != self.snapshot:
            raise ValueError("Otra captura. Copia una solicitud nueva para esta versión.")
        self.original, ledger = project(scope, self.facts, history(folder))
        self.nodes = {n.id: n for n in self.current.nodes}
        self.links = {flow.id: flow for flow in self.original.message_flows}
        self.gaps = []
        publications = {(row.get("source_sha256"), row.get("line"), row.get("service")): row["queue"]
                        for row in self.facts.values() if row.get("queue") and row.get("line") and row.get("source_sha256")}
        for row in ledger:
            if row["disposition"] == "PENDING":
                fact = self.facts[row["evidence_id"]]
                queue = publications.get((fact.get("source_sha256"), fact.get("line"), fact.get("service")))
                name = fact.get("service") or "Sin servicio"
                source = f"{name} · {queue}" if queue else name
                self.gaps.append(f"{source} · {row['reason']}\n{fact['id']}")
        self.items = {}
        self.original_text = {}
        for i, finding in enumerate(self.proposal.findings):
            if finding.label or finding.node_id:
                self.add(f"label:{i}", f"Etiqueta · {finding.node_id or 'sin nodo'}", finding.label or "", False)
            if finding.note:
                origin = self.facts.get(finding.evidence_id, {})
                name = origin.get("service") or "sin origen"
                self.add(f"note:{i}", f"Nota {i+1} · {name}", finding.note, finding.pending)
        for role, title in ROLES.items():
            if getattr(self.proposal, role):
                self.add(role, title, getattr(self.proposal, role), False)
        if not self.items:
            raise ValueError("La propuesta no contiene elementos comparables.")

    def signature(self):
        return fingerprint(self.folder / MODEL), package(self.folder)

    def add(self, key, title, text, pending):
        status, evidence, current = self.assess(key, text)
        current_pending = None
        if self.existing and key.startswith("note:"):
            uid = self.proposal.findings[int(key.split(":")[1])].evidence_id
            matches = [row for row in self.existing.findings if row.evidence_id == uid and row.note]
            if len(matches) == 1:
                current_pending = matches[0].pending
        self.items[key] = ReviewItem(key, title, text, pending, status, evidence, current, current_pending=current_pending)
        self.original_text[key] = self.items[key]

    def assess(self, key, text):
        current = ""
        ids = set()
        references = set(re.findall(r"\b(?:N|Msg)\d+\b", text))
        for ref in references:
            if ref not in self.nodes and ref not in self.links:
                return INVALID, f"{ref} no existe en el borrador.", current
        if re.search(r"\b[0-9a-fA-F]{4,63}(?:\.{3}|…)", text):
            return INVALID, "ID abreviado. Utiliza el identificador completo de la evidencia.", current
        for uid in re.findall(r"\b[0-9a-fA-F]{64}\b", text):
            if uid not in self.facts:
                return INVALID, f"Evidencia desconocida: {uid}", current
            ids.add(uid)
        if key in ROLES:
            current = getattr(self.existing, key) if self.existing else ""
        else:
            entry = self.proposal.findings[int(key.split(":")[1])]
            if entry.evidence_id not in self.facts:
                return INVALID, f"El caso no contiene el ID completo {entry.evidence_id}.", ""
            ids.add(entry.evidence_id)
            if key.startswith("label:"):
                node = self.nodes.get(entry.node_id)
                if not node or not entry.label or entry.evidence_id not in node.evidence_ids:
                    return INVALID, "La etiqueta requiere un nodo y una evidencia de ese mismo nodo.", ""
                current = node.name
                references.add(node.id)
            elif self.existing:
                current = "\n".join(f.note for f in self.existing.findings
                                    if f.evidence_id == entry.evidence_id and f.note)
        direct = ids.copy()
        for node in self.original.nodes:
            if node.id in references or direct.intersection(node.evidence_ids):
                ids.update(node.evidence_ids)
        reasons, details = [], []
        value = normalize(text)
        if "liquidacion" in value or "negocio" in value:
            details.append("Requiere criterio humano: una respuesta técnica no acredita el resultado de negocio.")
        status = HUMAN
        for flow in self.links.values():
            keys = {flow.id, flow.source_id, flow.target_id}
            related = direct.intersection(flow.evidence_ids)
            if not (keys & references or related):
                continue
            ids.update(flow.evidence_ids)
            pair = correlated(flow, self.facts)
            if not pair:
                details.append(f"{flow.id} · Sin pareja técnica observada inequívoca.")
                continue
            sent, recv = pair
            target = sent.get("queue") or f"{sent['verb']} {sent['path']}"
            details.append(f"{flow.id} · {flow.source_id} → {flow.target_id} · {flow.protocol} · {target}\n"
                           f"{sent.get('service')} → {recv.get('service')} · traza {sent['trace_group']} · "
                           f"órdenes {sent['order']} → {recv['order']}")
            if sent.get("queue"):
                details.append("Recepción técnica correlacionada (delivery: OBSERVED). "
                               "El procesamiento posterior y el resultado de negocio requieren otra prueba.")
                # Scope denials to the cited link, not to unrelated queues elsewhere in the report.
                for clause in re.split(r"\n|(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚ])", text):
                    part = normalize(clause)
                    if not (any(re.search(rf"\b{re.escape(k)}\b", clause) for k in keys)
                            or sent["queue"] in clause or (related and key not in ROLES)):
                        continue
                    if denies_receipt(part):
                        reasons.append(f"{flow.id}: el texto cuestiona una recepción técnica que consta en la traza.")
                        status = CONFLICT
                        break
            else:
                details.append("Petición y recepción HTTP vinculadas. No prueba la causalidad del proceso completo.")
                if status != CONFLICT and "correlacion" in value and "pendiente" in value:
                    status = PARTIAL
        for uid in sorted(ids, key=lambda ref: (ref not in direct, self.facts[ref].get("order", 0))):
            fact = self.facts[uid]
            if fact.get("status") == "CODE_CONFIRMED" and any(
                    self.facts[other].get("order") == fact.get("support_order")
                    and self.facts[other].get("status") == "OBSERVED"
                    and self.facts[other].get("service") == fact.get("service")
                    for other in ids
            ):
                details.append("La ruta HTTP tiene evidencia propia. La referencia Java no demuestra las ramas internas.")
                if status != CONFLICT and "ruta" in value and "pendiente" in value:
                    status = PARTIAL
            if fact.get("kind") == "response" and uid in direct:
                code = re.search(r"\b[1-5]\d{2}\b", fact["label"])
                codes = re.findall(r"\b(?:http|status|estado)\s*[:·]?\s*([1-5]\d{2})\b", value)
                if code and codes:
                    if any(n != code[0] for n in codes):
                        status = CONFLICT
                        reasons.append("El estado HTTP propuesto difiere del observado.")
                    elif key.startswith("label:") and status != CONFLICT and re.fullmatch(
                            r"(?:respuesta )?http\s*[·:]?\s*[1-5]\d{2}", value):
                        status = SUPPORTED
            details.append(f"{fact.get('status', '')} · {fact.get('label', '')}\n"
                           f"{fact.get('service', '')} · {fact.get('source', '')} · línea {fact.get('line','—')}\n{uid}")
        if not details:
            details.append("Sin referencias contrastables. Revisa la interpretación con el informe local.")
        return status, "\n\n".join(dict.fromkeys(reasons + details)), current or ""

    def decide(self, key, action, text=None, pending=None):
        item = self.items[key]
        if action in ("Descartar", "Sin decidir"):
            self.items[key] = replace(self.original_text[key], decision=action)
            return
        if self.original_text[key].status == INVALID:
            raise ValueError("Referencia inválida. Descarta la fila o corrige el JSON.")
        if action == "Aceptar":
            if self.original_text[key].status == CONFLICT:
                raise ValueError("Corrige la contradicción o descarta esta fila.")
            self.items[key] = replace(self.original_text[key], decision=action)
            return
        if action != "Editar" or not text or not text.strip():
            raise ValueError("Escribe la corrección antes de guardarla.")
        status, evidence, _ = self.assess(key, text.strip())
        if status in (CONFLICT, INVALID):
            raise ValueError(evidence.splitlines()[0])
        self.items[key] = replace(item, decision="Editado", text=text.strip(), status=status,
                                  evidence=evidence, pending=item.pending if pending is None else pending)

    def preview(self):
        selected = {k: v for k, v in self.items.items() if v.decision in ("Aceptar", "Editado")}
        if not selected:
            raise ValueError("Acepta o edita al menos un cambio para aplicar la propuesta.")
        data = {"snapshot": self.snapshot, "findings": []}
        data.update({k: selected[k].text for k in ROLES if k in selected})
        for i, item in enumerate(self.proposal.findings):
            label = selected.get(f"label:{i}")
            note = selected.get(f"note:{i}")
            if not label and not note:
                continue
            row = {"evidence_id": item.evidence_id, "pending": bool(note and note.pending)}
            if label:
                row.update(node_id=item.node_id, label=label.text)
            if note:
                row["note"] = note.text
            data["findings"].append(row)
        selection = Selection.model_validate(data)
        for key, item in selected.items():
            status, _, _ = self.assess(key, item.text)
            if status in (CONFLICT, INVALID):
                raise ValueError(f"{item.title}: corrige o descarta el conflicto.")
        projected = check_suggestions(selection, self.original, self.facts, self.snapshot)
        report = render_report(self.folder, projected, self.counts, selection)
        return selection, projected, report

    def summary(self, projected):
        lines = ["Se aplicarán únicamente los elementos aceptados o editados."]
        if self.existing:
            lines.append("Esta selección reemplaza la propuesta guardada. El borrador anterior quedará en Historial.")
        names = {n.id: n.name for n in self.current.nodes}
        lines.extend(["", "Cambios en actividades"])
        names_updated = [f"{n.id} · {names[n.id]} → {n.name}" for n in projected.nodes if n.name != names[n.id]]
        lines.extend(names_updated or ["Sin cambios de etiqueta."])
        for decision in ("Aceptar", "Editado", "Descartar", "Sin decidir"):
            rows = [r for r in self.items.values() if r.decision == decision]
            title = {"Aceptar": "Aceptados", "Editado": "Corregidos", "Descartar": "Descartados",
                     "Sin decidir": "Sin seleccionar · se omiten"}[decision]
            lines.extend(["", f"{title} ({len(rows)})"])
            for row in rows:
                state = " · Pendiente" if row.pending else ""
                lines.append(f"• {row.title}{state} · {row.text}")
        lines.extend(["", f"Cobertura resultante: {projected.coverage}",
                      f"Pendientes originales que se mantienen ({len(self.gaps)})", *self.gaps])
        return "\n".join(lines)

    def apply(self, templates):
        if self.signature() != self.before:
            raise ValueError("El borrador cambió desde la comparación. Vuelve a abrir la propuesta.")
        selected, _, report = self.preview()
        apply_selection(self.folder, selected, templates)
        return report
