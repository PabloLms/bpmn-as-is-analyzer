from __future__ import annotations

import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

from as_is_analyzer.models.process import ProcessModel


NS = {
    "bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "bpmndi": "http://www.omg.org/spec/BPMN/20100524/DI",
    "dc": "http://www.omg.org/spec/DD/20100524/DC",
    "di": "http://www.omg.org/spec/DD/20100524/DI",
}
for prefix, uri in NS.items():
    ET.register_namespace(prefix, uri)


def _tag(prefix: str, name: str) -> str:
    return f"{{{NS[prefix]}}}{name}"


def _xml_id(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_.-")
    return safe if safe and safe[0].isalpha() else f"id_{safe or 'element'}"


def _validate_xml(definitions: ET.Element) -> None:
    ids = [element.attrib["id"] for element in definitions.iter() if "id" in element.attrib]
    if len(ids) != len(set(ids)):
        raise ValueError("Generated BPMN contains duplicate IDs")
    known_ids = set(ids)
    for flow in definitions.iter(_tag("bpmn", "sequenceFlow")):
        for attribute in ("sourceRef", "targetRef"):
            if flow.attrib.get(attribute) not in known_ids:
                raise ValueError(f"BPMN sequence flow has invalid {attribute}")
    for element in definitions.iter():
        referenced = element.attrib.get("bpmnElement")
        if referenced and referenced not in known_ids:
            raise ValueError(f"BPMN DI references missing element {referenced!r}")
        if element.tag == _tag("bpmn", "participant") and element.attrib.get("processRef") not in known_ids:
            raise ValueError("BPMN participant references a missing process")


def _load_template(template_dir: Path) -> tuple[dict, dict, dict]:
    configs = []
    for filename in ("layout-standard.yaml", "element-mapping.yaml", "naming-conventions.yaml"):
        path = template_dir / filename
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"Template configuration must be a YAML mapping: {path}")
        configs.append(value)
    return tuple(configs)


def generate_bpmn(
    model: ProcessModel,
    output: Path,
    template_dir: Path = Path("templates/camunda7"),
) -> Path:
    """Write a non-executable BPMN collaboration with complete basic BPMN DI."""
    model.require_approved()
    layout, element_mapping, naming = _load_template(template_dir)
    if layout.get("orientation", "horizontal") != "horizontal":
        raise ValueError("The current BPMN layout supports horizontal orientation only")
    activity_tag = element_mapping.get("activity", "task")
    if activity_tag not in {"task", "serviceTask", "userTask"}:
        raise ValueError(f"Unsupported activity element mapping: {activity_tag!r}")
    prefixes = naming.get("ids", {}).get("prefixes", {})

    def prefixed(key: str, fallback: str, value: str) -> str:
        return _xml_id(f"{prefixes.get(key, fallback)}{value}")

    participant_layout = layout.get("participant", {})
    node_layout = layout.get("nodes", {})
    participant_x = int(participant_layout.get("x", 100))
    participant_y = int(participant_layout.get("y", 100))
    lane_height = int(participant_layout.get("lane_height", 120))
    start_x = int(node_layout.get("start_x", 130))
    horizontal_gap = int(node_layout.get("gap", 180))
    task_width = int(node_layout.get("task_width", 120))
    task_height = int(node_layout.get("task_height", 80))
    event_size = int(node_layout.get("event_size", 36))
    task_y = int(node_layout.get("task_y", 120))
    event_y = int(node_layout.get("event_y", 142))
    margin = int(node_layout.get("horizontal_margin", 80))
    if min(lane_height, horizontal_gap, task_width, task_height, event_size) < 1:
        raise ValueError("Template dimensions must be positive")

    definitions = ET.Element(_tag("bpmn", "definitions"), {
        "id": prefixed("definitions", "Definitions_", model.id),
        "targetNamespace": "https://example.invalid/as-is",
        "exporter": "BPMN AS-IS Analyzer",
        "exporterVersion": "0.1.0",
    })
    process_id = prefixed("process", "Process_", model.id)
    process = ET.SubElement(definitions, _tag("bpmn", "process"), {"id": process_id, "isExecutable": "false"})
    collaboration = ET.SubElement(definitions, _tag("bpmn", "collaboration"), {"id": prefixed("collaboration", "Collaboration_", model.id)})
    participant_id = prefixed("participant", "Participant_", model.id)
    ET.SubElement(collaboration, _tag("bpmn", "participant"), {
        "id": participant_id, "name": model.name, "processRef": process_id,
    })

    lanes = [(lane.id, lane.name) for lane in model.participants] or [("unassigned", "Unassigned")]
    lane_set = ET.SubElement(process, _tag("bpmn", "laneSet"), {"id": prefixed("lane_set", "LaneSet_", model.id)})
    lane_ids = {}
    lane_elements = {}
    for lane_ref, lane_name in lanes:
        lane_id = prefixed("lane", "Lane_", lane_ref)
        lane_ids[lane_ref] = lane_id
        lane_elements[lane_ref] = ET.SubElement(lane_set, _tag("bpmn", "lane"), {"id": lane_id, "name": lane_name})

    start_id = prefixed("start", "Start_", model.id)
    end_id = prefixed("end", "End_", model.id)
    start_event = ET.SubElement(process, _tag("bpmn", "startEvent"), {"id": start_id})
    for activity in model.activities:
        task_id = prefixed("task", "Activity_", activity.id)
        task = ET.SubElement(process, _tag("bpmn", activity_tag), {
            "id": task_id, "name": activity.name,
        })
        lane_id = lane_ids.get(activity.participant_id or "unassigned", next(iter(lane_ids.values())))
        lane = next(element for element in lane_elements.values() if element.attrib["id"] == lane_id)
        ET.SubElement(lane, _tag("bpmn", "flowNodeRef")).text = task_id
        detail = {
            "description": activity.description,
            "participant_id": activity.participant_id,
            "artifacts": [item.model_dump(mode="json") for item in activity.artifacts],
            "evidence_ids": activity.evidence_ids,
            "confidence": activity.confidence.value,
        }
        documentation = ET.SubElement(task, _tag("bpmn", "documentation"))
        documentation.text = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    end_event = ET.SubElement(process, _tag("bpmn", "endEvent"), {"id": end_id})
    first_lane = next(iter(lane_elements.values()))
    ET.SubElement(first_lane, _tag("bpmn", "flowNodeRef")).text = start_id
    ET.SubElement(first_lane, _tag("bpmn", "flowNodeRef")).text = end_id

    sequence_ids = []
    node_ids = [start_id, *[prefixed("task", "Activity_", activity.id) for activity in model.activities], end_id]
    for index, (source, target) in enumerate(zip(node_ids, node_ids[1:]), start=1):
        flow_id = prefixed("flow", "Flow_", f"{model.id}_{index}")
        sequence_ids.append(flow_id)
        ET.SubElement(process, _tag("bpmn", "sequenceFlow"), {"id": flow_id, "sourceRef": source, "targetRef": target})

    diagram = ET.SubElement(definitions, _tag("bpmndi", "BPMNDiagram"), {"id": prefixed("diagram", "Diagram_", model.id)})
    plane = ET.SubElement(diagram, _tag("bpmndi", "BPMNPlane"), {
        "id": prefixed("plane", "Plane_", model.id), "bpmnElement": collaboration.attrib["id"],
    })
    diagram_width = max(400, start_x + horizontal_gap * (len(node_ids) - 1) + max(task_width, event_size) - participant_x + margin)
    ET.SubElement(plane, _tag("bpmndi", "BPMNShape"), {
        "id": prefixed("shape", "Shape_", participant_id), "bpmnElement": participant_id, "isHorizontal": "true",
    })
    participant_shape = plane[-1]
    ET.SubElement(participant_shape, _tag("dc", "Bounds"), {
        "x": str(participant_x), "y": str(participant_y), "width": str(diagram_width), "height": str(lane_height * len(lanes)),
    })
    for lane_index, (lane_ref, _) in enumerate(lanes):
        lane_shape = ET.SubElement(plane, _tag("bpmndi", "BPMNShape"), {
            "id": prefixed("shape", "Shape_", lane_ids[lane_ref]), "bpmnElement": lane_ids[lane_ref], "isHorizontal": "true",
        })
        ET.SubElement(lane_shape, _tag("dc", "Bounds"), {
            "x": str(participant_x), "y": str(participant_y + lane_index * lane_height),
            "width": str(diagram_width), "height": str(lane_height),
        })
    positions = {}
    dimensions = {}
    activity_lanes = [lane_ids.get(item.participant_id or "unassigned", next(iter(lane_ids.values()))) for item in model.activities]
    for index, node_id in enumerate(node_ids):
        if index == 0 or index == len(node_ids) - 1:
            lane_index = 0
        else:
            lane_index = list(lane_ids.values()).index(activity_lanes[index - 1])
        x = start_x + index * horizontal_gap
        y = (event_y if index in (0, len(node_ids) - 1) else task_y) + lane_index * lane_height
        positions[node_id] = (x, y)
        node_shape = ET.SubElement(plane, _tag("bpmndi", "BPMNShape"), {
            "id": prefixed("shape", "Shape_", node_id), "bpmnElement": node_id,
        })
        width, height = (event_size, event_size) if index in (0, len(node_ids) - 1) else (task_width, task_height)
        dimensions[node_id] = (width, height)
        ET.SubElement(node_shape, _tag("dc", "Bounds"), {"x": str(x), "y": str(y), "width": str(width), "height": str(height)})
    for flow_id, source, target in zip(sequence_ids, node_ids, node_ids[1:]):
        edge = ET.SubElement(plane, _tag("bpmndi", "BPMNEdge"), {
            "id": prefixed("edge", "Edge_", flow_id), "bpmnElement": flow_id,
        })
        sx, sy = positions[source]
        tx, ty = positions[target]
        source_width, source_height = dimensions[source]
        _, target_height = dimensions[target]
        ET.SubElement(edge, _tag("di", "waypoint"), {"x": str(sx + source_width), "y": str(sy + source_height // 2)})
        ET.SubElement(edge, _tag("di", "waypoint"), {"x": str(tx), "y": str(ty + target_height // 2)})

    _validate_xml(definitions)
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(definitions, space="  ")
    ET.ElementTree(definitions).write(output, encoding="utf-8", xml_declaration=True)
    return output