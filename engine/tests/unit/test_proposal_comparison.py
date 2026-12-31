"""Comparison is local, selective and reversible up to the explicit apply action."""
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from as_is_analyzer.case_management import CaseManifest, CaseMode
from as_is_analyzer.review.agent_case import MODEL, REPORT, review_case
from as_is_analyzer.review.approval_v2 import record_paths
from as_is_analyzer.review.comparison import Comparison, CONFLICT, INVALID
from as_is_analyzer.review.refinement import read
from as_is_analyzer.review.workspace import (HANDOFF, PROPOSAL, prepare_case, validate_case)

TEMPLATES = Path("templates/camunda7")


@pytest.fixture
def response(tmp_path):
    folder = tmp_path / "example"
    folder.mkdir()
    for path in ("evidence.toon", "context.md", "correlation-report.json"):
        (folder / path).write_text("fixture")
    manifest = CaseManifest(case_id=folder.name, mode=CaseMode.DYNATRACE_ONLY, environment="uat",
                            created_at=datetime.now(timezone.utc), artifacts={"evidence": "evidence.toon"})
    events = []
    for n, (action, service, queue) in enumerate([("publish", "payments", "demo.valid"),
                                                    ("consume", "ledger", "demo.valid"),
                                                    ("publish", "payments", "demo.missing")], 1):
        events.append(dict(service=service, event=dict(kind="messaging", action=action, queue=queue,
                           message_id=f"item-{queue}"), dynatrace_trace_id="tx", dynatrace_span_id=str(n),
                           dynatrace_parent_span_id="1" if n==2 else None, source_row=n, source_sha256="a" * 64,
                           timestamp=f"2026-06-05T10:00:0{n}Z"))
    payload = dict(observed_components=[dict(component=s, service_id=s) for s in ("payments", "ledger")],
                   dynatrace_traces=[{"records":events}], har_exchanges=[])
    prepare_case(folder, SimpleNamespace(mode=manifest.mode, endpoint=None), payload, manifest)
    handoff = read(folder / HANDOFF)
    publication = next(f for f in handoff["findings"] if f.get("protocol") == "AMQP")
    receipt = next(f for f in handoff["findings"] if f.get("delivery") == "OBSERVED")
    graph, _ = validate_case(folder)
    flow = graph.message_flows[0]
    denial = f"{flow.id} carece de recepción correlacionada."
    result = dict(snapshot=handoff["snapshot"], analyst=denial, modeler="No se acredita el resultado del negocio.",
                  reviewer=denial, findings=[
                      dict(evidence_id=publication["id"], node_id=flow.source_id,
                           label="Enviar solicitud", note=denial, pending=True),
                      dict(evidence_id=receipt["id"], note="La entrega no fue confirmada.", pending=True)])
    return folder, result


def test_compare_is_read_only_and_preserves_correlated_delivery(response):
    folder, data = response
    before = {f:f.read_bytes() for f in folder.rglob("*") if f.is_file()}
    review = Comparison(folder, json.dumps(data))
    assert len(review.gaps) == 2
    assert any("demo.missing" in gap for gap in review.gaps)
    assert any("Causalidad de la secuencia" in gap for gap in review.gaps)
    assert all(r.decision == "Sin decidir" for r in review.items.values())
    assert {r.key for r in review.items.values() if r.status == CONFLICT} == {"analyst", "reviewer", "note:0", "note:1"}
    assert "demo.valid" in review.items["analyst"].evidence
    assert "OBSERVED" in review.items["reviewer"].evidence
    with pytest.raises(ValueError):
        review.preview()
    for action in ("Aceptar", "Editar"):
        with pytest.raises(ValueError):
            review.decide("note:0", action, data["analyst"])
    review.decide("label:0", "Aceptar")
    review.decide("modeler", "Aceptar")
    review.decide("reviewer", "Descartar")
    review.decide("note:1", "Editar", "Recepción técnica confirmada; falta verificar el negocio.", False)
    selected, projected, report = review.preview()
    assert len(selected.findings) == 2 and selected.findings[0].note is None
    assert data["analyst"] not in report and data["modeler"] in report
    assert not selected.findings[1].pending and selected.reviewer is None
    assert {f:f.read_bytes() for f in folder.rglob("*") if f.is_file()} == before
    review.apply(TEMPLATES)
    assert validate_case(folder)[0] == projected
    assert report == (folder / REPORT).read_text()
    assert not any(path.exists() for path in record_paths(folder / MODEL))
    assert Comparison(folder, (folder / PROPOSAL).read_text()).gaps == review.gaps
    assert all(n.name != "Enviar solicitud" for n in review.current.nodes)
    assert any(n.name == "Enviar solicitud" for n in projected.nodes)


def test_compare_block_foreign_evidence_mismatched_nodes_and_snapshot(response):
    folder, data = response
    data["findings"][0]["node_id"] = "N9999"
    data["findings"][1]["evidence_id"] = "not-in-this-case"
    review = Comparison(folder, json.dumps(data))
    assert review.items["label:0"].status == review.items["note:1"].status == INVALID
    with pytest.raises(ValueError):
        review.decide("label:0", "Aceptar")
    with pytest.raises(ValueError):
        review.decide("note:1", "Editar", "Cambio con una referencia inexistente.")
    review.decide("modeler", "Aceptar")
    selected, _, _ = review.preview()
    assert selected.findings == []
    review.apply(TEMPLATES)
    assert read(folder / PROPOSAL)["findings"] == []
    with pytest.raises(ValueError):
        Comparison(folder, json.dumps(dict(data, snapshot="other")))


def test_preview_cannot_overwrite_intervening_import_or_submitted_case(response):
    folder, data = response
    review = Comparison(folder, json.dumps(data))
    review.decide("modeler", "Aceptar")
    review.preview()
    review.decide("label:0", "Aceptar")
    review.apply(TEMPLATES)
    saved = (folder / REPORT).read_bytes()
    with pytest.raises(ValueError, match="cambió"):
        review.apply(TEMPLATES)
    review_case(folder, TEMPLATES)
    with pytest.raises(ValueError):
        Comparison(folder, json.dumps(data))
    assert (folder / REPORT).read_bytes() == saved


def test_uncertain_or_business_outcomes_are_not_delivery_conflicts(response):
    folder, data = response
    data["reviewer"] = "La cola demo.missing carece de recepción demostrada."
    data["analyst"] = "La recepción de demo.valid fue confirmada; no consta resultado de negocio."
    data["findings"][0]["note"] = "Recibo correlacionado. Procesamiento pendiente."
    review = Comparison(folder, json.dumps(data))
    assert all(review.items[k].status != CONFLICT for k in ("reviewer", "analyst", "note:0"))
    review.decide("note:0", "Aceptar")
    review.decide("note:0", "Sin decidir")
    assert review.items["note:0"].decision == "Sin decidir"


def test_preview_role_only_reopen_and_clear_unselected_renames(response):
    folder, data = response
    raw = json.dumps(data)
    first = Comparison(folder, raw)
    first.decide("label:0", "Aceptar")
    first.apply(TEMPLATES)
    second = Comparison(folder, raw)
    second.decide("modeler", "Aceptar")
    selection, graph, report = second.preview()
    assert selection.findings == []
    assert "Enviar solicitud" not in report and graph == first.original
    assert "Enviar solicitud" in second.summary(graph)
    second.apply(TEMPLATES)
    assert (folder / REPORT).read_text() == report
    saved = Comparison(folder, (folder / PROPOSAL).read_text())
    assert set(saved.items) == {"modeler"}
    assert len(list((folder / "refinements/history").glob("*/review.md"))) == 2


def test_compare_confirmation_is_scoped_to_the_session_and_status(response):
    folder, data = response
    data["analyst"] = "Recibo sin confirmar en otra cola."
    data["reviewer"] = "Se ha observado el recibo de demo.valid. No se confirma el resultado de negocio."
    data["findings"][0]["note"] = "Revisar causa de negocio con referencia 7dd4..."
    review = Comparison(folder, json.dumps(data))
    assert review.items["note:0"].status == INVALID
    assert review.items["reviewer"].status != CONFLICT
    assert review.items["analyst"].status != CONFLICT


def test_invalid_edits_and_duplicate_labels_never_change_draft(response):
    folder, data = response
    data["findings"].append(data["findings"][0].copy())
    candidate = (folder / MODEL).read_bytes()
    review = Comparison(folder, json.dumps(data))
    review.decide("label:0", "Aceptar")
    review.decide("label:2", "Aceptar")
    with pytest.raises(ValueError):
        review.preview()
    assert (folder / MODEL).read_bytes() == candidate and not (folder / PROPOSAL).exists()
    review.decide("label:2", "Descartar")
    assert len(review.preview()[0].findings) == 1
