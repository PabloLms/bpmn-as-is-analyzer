"""Explicit, evidence-backed process graphs. Approval is external to this contract."""
from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .process import Evidence

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Element(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Text


class GraphEvidence(Evidence):
    model_config = ConfigDict(extra="forbid")
    id: Text
    source: Text


class Pool(Element):
    name: Text


class SupportedElement(Element):
    evidence_ids: list[Text] = Field(min_length=1)


class TechnicalArtifact(SupportedElement):
    type: Literal["api", "java", "data", "message", "integration", "configuration"]
    name: Text
    description: Text | None = None
    service_id: Text | None = None
    endpoint: Text | None = None
    http_method: Text | None = None
    class_name: Text | None = None
    method: Text | None = None
    operation: Text | None = None
    resource: Text | None = None
    protocol: Text | None = None
    schema_ref: Text | None = None


class GraphElement(SupportedElement):
    artifact_ids: list[Text] = Field(default_factory=list)


class Node(GraphElement):
    participant_id: Text
    name: Text
    type: Literal["start", "messageStart", "end", "task", "serviceTask",
                  "userTask", "exclusiveGateway", "parallelGateway",
                  "sendTask", "receiveTask", "subProcess"]
    parent_id: Text | None = None
    description: str | None = None


class MessageFlow(GraphElement):
    source_id: Text
    target_id: Text
    protocol: Text | None = None


class SequenceFlow(GraphElement):
    source_id: Text
    target_id: Text
    condition: Text | None = None
    default: bool = Field(default=False, strict=True)


class DataReference(GraphElement):
    type: Literal["dataObject", "dataStore"]
    name: Text


class DataLink(GraphElement):
    activity_id: Text
    data_id: Text
    direction: Literal["input", "output"]


class Annotation(GraphElement):
    node_id: Text
    text: Text


class ProcessModelV2(Element):
    schema_version: Literal[2]
    version: int = Field(default=1, ge=1, strict=True)
    name: Text
    description: str | None = None
    status: Literal["DRAFT"] = "DRAFT"
    artifacts: list[TechnicalArtifact] = Field(default_factory=list)
    coverage: Literal["PARTIAL", "COMPLETE"] = "PARTIAL"
    participants: list[Pool] = Field(min_length=1)
    evidence: list[GraphEvidence] = Field(min_length=1)
    nodes: list[Node] = Field(min_length=1)
    sequence_flows: list[SequenceFlow]
    message_flows: list[MessageFlow]
    data_references: list[DataReference] = Field(default_factory=list)
    data_links: list[DataLink] = Field(default_factory=list)
    annotations: list[Annotation] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_graph(self) -> ProcessModelV2:
        ids = {self.id}
        for group in (self.participants, self.evidence, self.artifacts, self.nodes,
                      self.sequence_flows, self.message_flows, self.data_references,
                      self.data_links, self.annotations):
            for item in group:
                if item.id in ids:
                    raise ValueError(f"Duplicate ID: {item.id}")
                ids.add(item.id)

        pools = {p.id for p in self.participants}
        evidence = {e.id for e in self.evidence}
        nodes = {node.id: node for node in self.nodes}
        artifacts = {a.id for a in self.artifacts}
        for item in (*self.artifacts, *self.nodes, *self.sequence_flows, *self.message_flows,
                     *self.data_references, *self.data_links, *self.annotations):
            if set(item.evidence_ids) - evidence:
                raise ValueError(f"{item.id}: missing evidence")
            if isinstance(item, GraphElement) and set(item.artifact_ids) - artifacts:
                raise ValueError(f"{item.id}: missing technical artifact")
        for node in self.nodes:
            if node.participant_id not in pools:
                raise ValueError(f"{node.id}: unknown participant")

            if node.parent_id:
                parent = nodes.get(node.parent_id)
                if (not parent or parent.type != "subProcess" or parent.parent_id
                        or parent.participant_id != node.participant_id
                        or node.type in {"subProcess", "messageStart"}):
                    raise ValueError(f"{node.id}: invalid embedded subprocess scope")

        references = {item.id for item in self.data_references}
        scopes = {}
        for link in self.data_links:
            activity = nodes.get(link.activity_id)
            if not activity or activity.type not in {"task", "serviceTask", "sendTask",
                                                       "receiveTask", "userTask", "subProcess"}:
                raise ValueError(f"{link.id}: invalid data activity")
            if link.data_id not in references:
                raise ValueError(f"{link.id}: unknown data reference")
            scope = activity.parent_id or activity.participant_id
            if scopes.setdefault(link.data_id, scope) != scope:
                raise ValueError(f"{link.id}: data reference crosses scopes")
        if references - scopes.keys():
            raise ValueError("Unlinked data reference")
        for note in self.annotations:
            if note.node_id not in nodes:
                raise ValueError(f"{note.id}: unknown annotation target")

        defaults = set()
        for flow in (*self.sequence_flows, *self.message_flows):
            source, target = nodes.get(flow.source_id), nodes.get(flow.target_id)
            if source is None or target is None:
                raise ValueError(f"{flow.id}: unknown endpoint")
            same_pool = source.participant_id == target.participant_id
            if isinstance(flow, MessageFlow):
                if source.parent_id or target.parent_id:
                    raise ValueError(f"{flow.id}: unsupported embedded message endpoint")
                if same_pool:
                    raise ValueError(f"{flow.id}: messages must cross participants")
                if source.type not in {"sendTask", "serviceTask", "task", "userTask", "end"} or (
                    target.type not in {"receiveTask", "serviceTask", "task", "userTask", "messageStart"}
                ):
                    raise ValueError(f"{flow.id}: invalid message direction")
                continue
            if not same_pool or source is target or source.parent_id != target.parent_id:
                raise ValueError(f"{flow.id}: invalid sequence endpoints")
            if source.type == "end" or target.type in {"start", "messageStart"}:
                raise ValueError(f"{flow.id}: invalid event direction")
            if (flow.condition or flow.default) and source.type != "exclusiveGateway":
                raise ValueError(f"{flow.id}: expected exclusive gateway")
            if flow.default:
                if flow.condition or source.id in defaults:
                    raise ValueError(f"{flow.id}: invalid default flow")
                defaults.add(source.id)
        self._validate_paths(nodes, pools)
        return self

    def _validate_paths(self, nodes: dict[str, Node], pools: set[str]) -> None:
        incoming = defaultdict(set)
        outgoing = defaultdict(set)
        branches = defaultdict(list)
        seen_edges = set()
        for edge in self.sequence_flows:
            key = (edge.source_id, edge.target_id, edge.condition, edge.default)
            if key in seen_edges:
                raise ValueError(f"{edge.id}: duplicate sequence")
            seen_edges.add(key)
            incoming[edge.target_id].add(edge.source_id)
            outgoing[edge.source_id].add(edge.target_id)
            branches[edge.source_id].append(edge)

        starts = {n.id for n in self.nodes if n.type in {"start", "messageStart"}}
        ends = {n.id for n in self.nodes if n.type == "end"}
        for kind, keys in (("start", starts), ("end", ends)):
            scopes = pools | {n.id for n in self.nodes if n.type == "subProcess"}
            missing = scopes - {nodes[key].parent_id or nodes[key].participant_id for key in keys}
            if missing:
                raise ValueError(f"Missing {kind} for participants: {sorted(missing)}")

        def reachable(seeds, adjacency):
            seen = set(seeds)
            pending = list(seen)
            while pending:
                for key in adjacency[pending.pop()]:
                    if key not in seen:
                        seen.add(key)
                        pending.append(key)
            return seen

        for label, seeds, adjacency in (("unreachable from start", starts, outgoing),
                                        ("cannot reach end", ends, incoming)):
            missing = nodes.keys() - reachable(seeds, adjacency)
            if missing:
                raise ValueError(f"{label}: {sorted(missing)}")

        targets = {m.target_id for m in self.message_flows}
        for key, node in nodes.items():
            if node.type == "messageStart" and key not in targets:
                raise ValueError(f"{key}: messageStart requires a message")
            if node.type in {"parallelGateway", "exclusiveGateway"}:
                if len(incoming[key]) < 2 and len(branches[key]) < 2:
                    raise ValueError(f"{key}: gateway must split or join")
                if node.type == "exclusiveGateway" and len(branches[key]) > 1:
                    if any(not (e.condition or e.default) for e in branches[key]):
                        raise ValueError(f"{key}: unguarded exclusive branch")
            if len(branches[key]) == 1 and (branches[key][0].condition or branches[key][0].default):
                raise ValueError(f"{key}: condition or default requires a split")

        # Message starts cannot bootstrap a circular chain of waiting pools.
        for edge in self.message_flows:
            if nodes[edge.target_id].type == "messageStart":
                outgoing[edge.source_id].add(edge.target_id)
        roots = {key for key in starts if nodes[key].type == "start"}
        blocked = starts - reachable(roots, outgoing)
        if blocked:
            raise ValueError(f"Untriggerable message starts: {sorted(blocked)}")
