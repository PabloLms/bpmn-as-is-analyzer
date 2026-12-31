"""Documentary BPMN 2.0 export of an externally approved v2 collaboration."""
from collections import defaultdict
import json
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.review.approval_v2 import verify_v2
from as_is_analyzer.toon.codec import read_model_payload
from .generator import _load_template, _tag, _validate_xml, _xml_id
from .layout_v2 import layout_graph


def _add(parent, tag, **attrs):
    return ET.SubElement(parent, _tag("bpmn", tag), attrs)


def _document(element, data):
    _add(element, "documentation").text = json.dumps(data, ensure_ascii=False, sort_keys=True)


def _activity_io(element, links, data, ids, allocate):
    spec = _add(element, "ioSpecification", id=allocate("io", element.get("id")))
    ordered = sorted(links, key=lambda link: link.direction)
    ports = {}
    for link in ordered:
        port = "data" + link.direction.capitalize()
        ports[link.id] = allocate(port, link.id)
        _add(spec, port, id=ports[link.id], name=data[link.data_id].name)
    for direction in ("input", "output"):
        group = _add(spec, direction + "Set")
        for link in ordered:
            if link.direction == direction:
                _add(group, "data" + direction.capitalize() + "Refs").text = ports[link.id]
    for link in ordered:
        tag = "data" + link.direction.capitalize() + "Association"
        association = _add(element, tag, id=ids[link.id])
        _document(association, link.model_dump(mode="json"))
        source, target = ids[link.data_id], ports[link.id]
        if link.direction == "output":
            source, target = target, source
        _add(association, "sourceRef").text = source
        _add(association, "targetRef").text = target


def _diagram(root, collaboration, graph, ids, layout, associations):
    boxes, paths = layout_graph(graph, layout)
    diagram = ET.SubElement(root, _tag("bpmndi", "BPMNDiagram"), id="Diagram_1")
    plane = ET.SubElement(diagram, _tag("bpmndi", "BPMNPlane"), id="Plane_1",
                          bpmnElement=collaboration.get("id"))
    message_ports_below = set()
    for flow in graph.message_flows:
        a, b = flow.source_id, flow.target_id
        message_ports_below.add(a if boxes[a].cy < boxes[b].cy else b)
    ordered = sorted(graph.nodes, key=lambda n: bool(n.parent_id))
    for element in [*graph.participants, *ordered, *graph.data_references, *graph.annotations]:
        ref = ids[element.id]
        shape = ET.SubElement(plane, _tag("bpmndi", "BPMNShape"), id="Shape_" + ref, bpmnElement=ref)
        kind = getattr(element, "type", None)
        if kind == "subProcess":
            shape.set("isExpanded", "true")
        if kind is None and element.id not in associations:
            shape.set("isHorizontal", "true")
        if kind == "exclusiveGateway":
            shape.set("isMarkerVisible", "true")
        box = boxes[element.id]
        ET.SubElement(shape, _tag("dc", "Bounds"), x=str(box.x), y=str(box.y),
                      width=str(box.w), height=str(box.h))
        if kind in {"dataObject", "dataStore"}:
            label = ET.SubElement(shape, _tag("bpmndi", "BPMNLabel"))
            ET.SubElement(label, _tag("dc", "Bounds"), x=str(box.cx - 74), y=str(box.y - 42),
                          width="148", height="36")
        if kind in {"start", "messageStart", "end", "exclusiveGateway", "parallelGateway"}:
            label = ET.SubElement(shape, _tag("bpmndi", "BPMNLabel"))
            above = kind.endswith("Gateway") or element.id in message_ports_below
            label_y = box.y - 38 if above else box.y + box.h + 6
            ET.SubElement(label, _tag("dc", "Bounds"), x=str(box.cx - 65), y=str(label_y),
                          width="130", height="32")
    conditions = {e.id for e in graph.sequence_flows if e.condition}
    for key, points in paths.items():
        ref = associations.get(key, ids[key])
        edge = ET.SubElement(plane, _tag("bpmndi", "BPMNEdge"), id="Edge_" + ref, bpmnElement=ref)
        for x, y in points:
            ET.SubElement(edge, _tag("di", "waypoint"), x=str(x), y=str(y))
        if key in conditions:
            (x, y), (u, v) = max(zip(points, points[1:]),
                                 key=lambda pair: abs(pair[0][0] - pair[1][0]))
            label = ET.SubElement(edge, _tag("bpmndi", "BPMNLabel"))
            ET.SubElement(label, _tag("dc", "Bounds"), x=str((x + u) // 2 - 50),
                          y=str(y - 32), width="100", height="28")


def _render(graph: ProcessModelV2, template_dir: Path, *, draft=False) -> bytes:
    layout, mapping, naming = _load_template(template_dir)
    metadata = yaml.safe_load((template_dir / "template-version.yaml").read_text(encoding="utf-8"))
    if not isinstance(metadata, dict) or metadata.get("executable") is not False or str(metadata.get("bpmn_version")) != "2.0":
        raise ValueError("Expected a documentary BPMN 2.0 template")
    base = ET.parse(template_dir / "collaboration-base.bpmn").getroot()
    if base.tag != _tag("bpmn", "definitions") or not base.get("targetNamespace"):
        raise ValueError("Invalid BPMN definitions template")
    prefixes = naming["ids"]["prefixes"]
    used = {"Diagram_1", "Plane_1"}

    def allocate(kind, key):
        prefix = prefixes.get(kind, kind.capitalize() + "_")
        base_id = _xml_id(prefix + key)
        value = base_id
        suffix = 1
        while value in used:
            suffix += 1
            value = f"{base_id}_{suffix}"
        used.add(value)
        return value

    root = ET.Element(base.tag, id=allocate("definitions", graph.id),
                      targetNamespace=base.get("targetNamespace"))
    collaboration = _add(root, "collaboration", id=allocate("collaboration", graph.id), name=graph.name)
    if draft:
        collaboration.set("name", "BORRADOR · " + graph.name)
    metadata = graph.model_dump(mode="json", exclude_none=True, exclude={
        "nodes", "participants", "sequence_flows", "message_flows", "status", "evidence",
        "data_links", "data_references", "annotations"})
    if draft:
        metadata["status"] = "DRAFT"
    metadata["evidence"] = [e.model_dump(mode="json", exclude_none=True, exclude={"excerpt"})
                            for e in graph.evidence]
    _document(collaboration, metadata)
    ids, processes = {}, {}
    for pool in graph.participants:
        ids[pool.id] = allocate("participant", pool.id)
        process = _add(root, "process", id=allocate("process", pool.id), name=("BORRADOR · " if draft else "") + pool.name,
                       isExecutable="false")
        processes[pool.id] = process
        participant = _add(collaboration, "participant", id=ids[pool.id], name=pool.name,
                           processRef=process.get("id"))
        _document(participant, {"id": pool.id})

    incoming, outgoing, defaults = defaultdict(list), defaultdict(list), {}
    for edge in graph.sequence_flows:
        ids[edge.id] = allocate("flow", edge.id)
        incoming[edge.target_id].append(ids[edge.id])
        outgoing[edge.source_id].append(ids[edge.id])
        if edge.default:
            defaults[edge.source_id] = ids[edge.id]
    owners, elements = {}, {}
    data = {d.id: d for d in graph.data_references}
    links = defaultdict(list)
    for item in graph.data_references:
        ids[item.id] = allocate(item.type + "Ref", item.id)
    for link in graph.data_links:
        links[link.activity_id].append(link)
        ids[link.id] = allocate("dataAssociation", link.id)
    senders = {edge.source_id for edge in graph.message_flows}
    if mapping.get("start") != "startEvent" or mapping.get("end") != "endEvent":
        raise ValueError("Unsupported event mapping")
    tags = {"start": mapping["start"], "messageStart": "startEvent", "end": mapping["end"]}
    for node in sorted(graph.nodes, key=lambda n: bool(n.parent_id)):
        key = node.id
        owners[key] = elements[node.parent_id] if node.parent_id else processes[node.participant_id]
        kind = tags.get(node.type, node.type)
        prefix = {"startEvent": "start", "endEvent": "end"}.get(kind, "task")
        ids[key] = allocate(prefix, key)
        element = _add(owners[key], kind, id=ids[key], name=node.name)
        elements[key] = element
        _document(element, node.model_dump(mode="json", exclude_none=True))
        if key in defaults:
            element.set("default", defaults[key])
        for ref in incoming[key]:
            _add(element, "incoming").text = ref
        for ref in outgoing[key]:
            _add(element, "outgoing").text = ref
        if links[key]:
            _activity_io(element, links[key], data, ids, allocate)
        if node.type == "messageStart" or (node.type == "end" and key in senders):
            _add(element, "messageEventDefinition", id=allocate("event", key))

    for edge in graph.sequence_flows:
        flow = _add(owners[edge.source_id], "sequenceFlow", id=ids[edge.id],
                    sourceRef=ids[edge.source_id], targetRef=ids[edge.target_id])
        _document(flow, edge.model_dump(mode="json", exclude_none=True))
        if edge.condition:
            flow.set("name", edge.condition)
            expression = _add(flow, "conditionExpression")
            expression.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
            expression.set("xsi:type", "bpmn:tFormalExpression")
            expression.text = edge.condition
    for edge in graph.message_flows:
        ids[edge.id] = allocate("messageFlow", edge.id)
        flow = _add(collaboration, "messageFlow", id=ids[edge.id],
                    sourceRef=ids[edge.source_id], targetRef=ids[edge.target_id])
        _document(flow, edge.model_dump(mode="json", exclude_none=True))
    scopes = {link.data_id: owners[link.activity_id] for link in graph.data_links}
    for item in graph.data_references:
        owner = scopes[item.id]
        definition = allocate(item.type, item.id)
        _add(root if item.type == "dataStore" else owner, item.type, id=definition, name=item.name)
        ref = _add(owner, item.type + "Reference", id=ids[item.id], name=item.name,
                   **{item.type + "Ref": definition})
        _document(ref, item.model_dump(mode="json"))
    associations = {}
    for note in graph.annotations:
        owner = owners[note.node_id]
        ids[note.id] = allocate("annotation", note.id)
        annotation = _add(owner, "textAnnotation", id=ids[note.id])
        _document(annotation, note.model_dump(mode="json", exclude={"text"}))
        _add(annotation, "text").text = note.text
        associations[note.id] = allocate("association", note.id)
        _add(owner, "association", id=associations[note.id], sourceRef=ids[note.node_id],
             targetRef=ids[note.id], associationDirection="None")
    _diagram(root, collaboration, graph, ids, layout, associations)
    _validate_xml(root)
    ET.indent(root)
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    ET.fromstring(data)
    return data


def preview_bpmn_v2(folder: Path, template_dir: Path) -> Path:
    """Render the validated candidate in an isolated, non-executable preview."""
    from ..review.modeling import validate_case
    from tempfile import NamedTemporaryFile

    graph, _ = validate_case(folder)
    data = _render(graph, template_dir, draft=True)
    directory = folder / "preview"
    if directory.is_symlink():
        raise ValueError("La carpeta provisional debe pertenecer al caso.")
    directory.mkdir(exist_ok=True)
    output = directory / f"borrador-v{graph.version}.bpmn"
    stream = NamedTemporaryFile(dir=directory, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temp.replace(output)
    finally:
        temp.unlink(missing_ok=True)
    return output


def generate_bpmn_v2(model: Path, output: Path, context: Path, evidence: Path,
                     template_dir: Path = Path("templates/camunda7"), *, version: int) -> Path:
    approval = verify_v2(model, context, evidence, template_dir)
    graph = ProcessModelV2.model_validate(read_model_payload(model))
    if version != graph.version:
        raise ValueError(f"Requested version {version} does not match model version {graph.version}")
    if output.resolve().is_relative_to(template_dir.resolve()):
        raise ValueError("Output cannot modify the approved template")
    try:
        data = _render(graph, template_dir)
    except (ET.ParseError, yaml.YAMLError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid BPMN template or XML: {exc}") from exc
    if verify_v2(model, context, evidence, template_dir) != approval:
        raise ValueError("Approval changed during generation")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(data)
    return output
