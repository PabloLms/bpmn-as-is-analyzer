import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from as_is_analyzer.bpmn.generator import NS
from as_is_analyzer.bpmn.generator_v2 import generate_bpmn_v2
from as_is_analyzer.cli import build_parser, run
from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.review.approval_v2 import approve_v2, submit_v2
from as_is_analyzer.toon.codec import dump_process_model

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "templates/camunda7"


def scenario(kind):
    data = json.loads((ROOT / "examples/process-v2.json").read_bytes())
    if kind == "message":
        return data
    data["participants"] = data["participants"][:1]
    data["message_flows"] = []
    data["nodes"] = []
    data["sequence_flows"] = []
    data["artifacts"] = []

    def node(key, tag):
        data["nodes"].append(dict(id=key, name=key, type=tag, participant_id="A", evidence_ids=["E1"]))

    def link(a, b, **attrs):
        data["sequence_flows"].append(dict(id=f"f{len(data['sequence_flows'])}", source_id=a,
                                           target_id=b, evidence_ids=["E1"], **attrs))

    node("end", "end")
    node("begin", "start")
    node("a b", "userTask")
    link("begin", "a b")
    if kind == "linear":
        link("a b", "end")
    else:
        gateway = "parallelGateway" if kind == "parallel" else "exclusiveGateway"
        node("split", gateway)
        link("a b", "split")
        if kind == "loop":
            link("split", "a b", condition="retry")
            link("split", "end", default=True)
        else:
            node("a_b", "serviceTask")
            node("second", "task")
            node("join", gateway)
            link("split", "a_b", **({} if kind == "parallel" else {"condition": "x < 3 & y"}))
            link("split", "second", **({} if kind == "parallel" else {"default": True}))
            link("second", "join")
            link("a_b", "join")
            link("join", "end")
    return data


def prepare(folder, kind, suffix=".json"):
    model = folder / ("candidate" + suffix)
    context = folder / "context.md"
    evidence = folder / "evidence.json"
    graph = ProcessModelV2.model_validate(scenario(kind))
    model.write_text(dump_process_model(graph, model), encoding="utf-8")
    context.write_text("Synthetic case", encoding="utf-8")
    evidence.write_text(json.dumps({"E1": "demo"}), encoding="utf-8")
    return model, context, evidence, TEMPLATE


@pytest.mark.parametrize("kind", ["linear", "exclusive", "parallel", "loop", "message"])
def test_export(tmp_path, kind):
    model, context, evidence, template = bundle = prepare(tmp_path, kind)
    submit_v2(*bundle)
    approve_v2(*bundle, "Synthetic reviewer")
    output = generate_bpmn_v2(model, tmp_path / f"{kind}.bpmn", context, evidence, template, version=1)
    copy = generate_bpmn_v2(model, tmp_path / "copy.bpmn", context, evidence, template, version=1)
    assert output.read_bytes() == copy.read_bytes()
    root = ET.parse(output)
    graph = scenario(kind)
    processes = root.findall("bpmn:process", NS)
    assert len(processes) == len(graph["participants"])
    assert all(p.get("isExecutable") == "false" for p in processes)
    pools = root.findall(".//bpmn:participant", NS)
    assert {p.get("processRef") for p in pools} == {p.get("id") for p in processes}
    shapes = root.findall(".//bpmndi:BPMNShape", NS)
    assert len(shapes) == len(pools) + len(graph["nodes"])
    edges = root.findall(".//bpmndi:BPMNEdge", NS)
    flows = root.findall(".//bpmn:sequenceFlow", NS) + root.findall(".//bpmn:messageFlow", NS)
    assert len(flows) == len(graph["sequence_flows"]) + len(graph["message_flows"])
    assert {e.get("bpmnElement") for e in edges} == {f.get("id") for f in flows}
    boxes = {}
    for shape in shapes:
        if shape.get("isHorizontal"):
            continue
        bounds = shape.find("dc:Bounds", NS)
        x, y, w, h = [int(bounds.get(k)) for k in ("x", "y", "width", "height")]
        for l, t, r, b in boxes.values():
            assert x >= r or x+w <= l or y >= b or y+h <= t
        boxes[shape.get("bpmnElement")] = (x, y, x+w, y+h)
    for edge in edges:
        pts = [(int(pt.get("x")), int(pt.get("y"))) for pt in edge.findall("di:waypoint", NS)]
        assert len(pts) >= 2
        for (x, y), (u, v) in zip(pts, pts[1:]):
            assert (x == u) != (y == v)
            for l, t, r, b in boxes.values():
                assert max(x,u) <= l or min(x,u) >= r or max(y,v) <= t or min(y,v) >= b
    for process in processes:
        local = {item.get("id") for item in process}
        for flow in process.findall("bpmn:sequenceFlow", NS):
            assert flow.get("sourceRef") in local and flow.get("targetRef") in local
    if kind == "exclusive":
        split = root.find(".//bpmn:exclusiveGateway[@default]", NS)
        assert split.get("default") in {f.get("id") for f in flows}
        assert root.find(".//bpmn:conditionExpression", NS).text == "x < 3 & y"
    if kind == "parallel":
        assert len(root.findall(".//bpmn:parallelGateway", NS)) == 2
    if kind == "message":
        assert root.find(".//bpmn:startEvent/bpmn:messageEventDefinition", NS) is not None
        assert root.find(".//bpmn:collaboration/bpmn:messageFlow", NS) is not None
        assert "demo.received" in root.find(".//bpmn:collaboration/bpmn:documentation", NS).text


def test_cli_approved_toon(tmp_path):
    model, context, evidence, template = bundle = prepare(tmp_path, "message", ".toon")
    args = build_parser().parse_args(["generate-bpmn", "--flow", str(model), "--version", "1",
                                     "--context", str(context), "--evidence", str(evidence),
                                     "--template-dir", str(template), "--output-dir", str(tmp_path)])
    output = tmp_path / "candidate/v1.bpmn"
    with pytest.raises(ValueError, match="Submit"):
        run(args)
    submit_v2(*bundle)
    with pytest.raises(ValueError, match="Missing external approval"):
        run(args)
    assert not output.exists()
    approve_v2(*bundle, "Synthetic reviewer")
    assert run(args) == 0
    assert output.is_file()
    with pytest.raises(FileExistsError):
        run(args)
    args.version = 2
    with pytest.raises(ValueError, match="version"):
        run(args)
    context.write_text("Changed")
    with pytest.raises(ValueError, match="invalidated"):
        run(args)
    assert not (tmp_path / "candidate/v2.bpmn").exists()


def test_callback_and_redaction(tmp_path):
    model, context, evidence, template = bundle = prepare(tmp_path, "message")
    graph = scenario("message")
    graph["evidence"][0]["excerpt"] = "synthetic-private-detail"
    graph["message_flows"].append(dict(id="callback", source_id="endB", target_id="send",
                                       evidence_ids=["E1"]))
    graph["nodes"][0]["type"] = "serviceTask"
    model.write_text(json.dumps(graph))
    submit_v2(*bundle)
    approve_v2(*bundle, "Synthetic reviewer")
    output = generate_bpmn_v2(model, tmp_path / "callback.bpmn", context, evidence, template, version=1)
    assert b"synthetic-private-detail" not in output.read_bytes()
    root = ET.parse(output)
    assert len(root.findall(".//bpmn:messageFlow", NS)) == 2
    assert root.find(".//bpmn:endEvent/bpmn:messageEventDefinition", NS) is not None
    assert root.find(".//bpmn:serviceTask", NS) is not None


def test_changed_template_rejected(tmp_path):
    import shutil

    model, context, evidence, original = prepare(tmp_path, "linear")
    template = shutil.copytree(original, tmp_path / "template")
    submit_v2(model, context, evidence, template)
    approve_v2(model, context, evidence, template, "Synthetic reviewer")
    with (template / "layout-standard.yaml").open("a") as stream:
        stream.write("\n# changed\n")
    output = tmp_path / "invalid.bpmn"
    with pytest.raises(ValueError, match="invalidated"):
        generate_bpmn_v2(model, output, context, evidence, template, version=1)
    assert not output.exists()
