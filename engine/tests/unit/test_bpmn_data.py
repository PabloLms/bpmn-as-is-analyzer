import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pydantic import ValidationError

from as_is_analyzer.bpmn.generator import NS
from as_is_analyzer.bpmn.generator_v2 import generate_bpmn_v2
from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.review.approval_v2 import approve_v2, submit_v2
from as_is_analyzer.toon.codec import dump_process_model

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples/bpmn-data"


@pytest.mark.parametrize("source", sorted(EXAMPLES.glob("*.json")), ids=lambda p: p.stem)
@pytest.mark.parametrize("suffix", [".toon", ".json"])
def test_data_diagram(source, suffix, tmp_path):
    graph = ProcessModelV2.model_validate_json(source.read_bytes())
    model = tmp_path / ("candidate" + suffix)
    model.write_text(dump_process_model(graph, model), encoding="utf-8")
    context, evidence = tmp_path / "context.md", tmp_path / "evidence.json"
    context.write_text(graph.name, encoding="utf-8")
    evidence.write_text('{"E1":"Synthetic case"}')
    template = ROOT / "templates/camunda7"
    submit_v2(model, context, evidence, template)
    approve_v2(model, context, evidence, template, "Synthetic test")
    out = generate_bpmn_v2(model, tmp_path / "demo.bpmn", context, evidence, template, version=1)
    root = ET.parse(out)
    objects = {e.get("id"): e for e in root.iter() if e.get("id")}
    shapes = {s.get("bpmnElement"): s for s in root.findall(".//bpmndi:BPMNShape", NS)}
    edges = {e.get("bpmnElement"): e for e in root.findall(".//bpmndi:BPMNEdge", NS)}
    assert len(shapes) == len(graph.nodes) + len(graph.annotations) + len(graph.data_references) + 1
    assert len(edges) == len(graph.sequence_flows) + len(graph.data_links) + len(graph.annotations)
    for item in graph.data_references:
        ref = root.find(f".//bpmn:{item.type}Reference[@name='{item.name}']", NS)
        assert ref.get("id") in shapes
        assert objects[ref.get(item.type + "Ref")].get("name") == item.name
    for direction in ("input", "output"):
        tag = "data" + direction.capitalize()
        associations = root.findall(f".//bpmn:{tag}Association", NS)
        assert len(associations) == sum(a.direction == direction for a in graph.data_links)
        for assoc in associations:
            assert assoc.get("id") in edges
            source_id = assoc.findtext("bpmn:sourceRef", namespaces=NS)
            target_id = assoc.findtext("bpmn:targetRef", namespaces=NS)
            port, ref = (target_id, source_id) if direction == "input" else (source_id, target_id)
            assert objects[port].tag == "{" + NS["bpmn"] + "}" + tag
            assert ref in shapes
    for note in graph.annotations:
        annotation = next(a for a in root.findall(".//bpmn:textAnnotation", NS)
                          if a.findtext("bpmn:text", namespaces=NS) == note.text)
        link = root.find(f".//bpmn:association[@targetRef='{annotation.get('id')}']", NS)
        assert link.get("id") in edges and link.get("associationDirection") == "None"
    for sub in root.findall(".//bpmn:subProcess", NS):
        assert shapes[sub.get("id")].get("isExpanded") == "true"
        assert sub.find("bpmn:startEvent", NS) is not None
        assert sub.find("bpmn:endEvent", NS) is not None
        def bounds(key):
            box = shapes[key].find("dc:Bounds", NS)
            return [int(box.get(k)) for k in ("x", "y", "width", "height")]
        x, y, w, h = bounds(sub.get("id"))
        for child in sub:
            if child.get("id") in shapes:
                a, b, c, d = bounds(child.get("id"))
                assert x < a and y < b and a+c < x+w and b+d < y+h


@pytest.mark.parametrize("section,change", [
    ("nodes", {"parent_id": "issue"}),
    ("data_links", {"data_id": "missing"}),
    ("data_links", {"activity_id": "enter"}),
    ("data_links", {"direction": "unknown"}),
    ("annotations", {"node_id": "missing"}),
    ("annotations", {"evidence_ids": ["unknown"]}),
    ("sequence_flows", {"target_id": "fetch"}),
])
def test_invalid_scope_or_reference(section, change):
    data = json.loads((EXAMPLES / "05-conciliacion.json").read_bytes())
    data[section][0].update(change)
    with pytest.raises(ValidationError):
        ProcessModelV2.model_validate(data)


def test_data_cannot_cross_subprocess_boundary():
    data = json.loads((EXAMPLES / "05-conciliacion.json").read_bytes())
    data["data_links"].append(dict(data["data_links"][0], id="other", activity_id="issue"))
    with pytest.raises(ValidationError, match="crosses scopes"):
        ProcessModelV2.model_validate(data)
