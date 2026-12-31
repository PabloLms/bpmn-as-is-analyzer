import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from as_is_analyzer.cli import build_parser, run
from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.toon.codec import dump_process_model, load_process_model


@pytest.fixture
def graph():
    def node(key, kind, pool="A"):
        return dict(id=key, name=key, participant_id=pool, type=kind, evidence_ids=["E"])

    def edge(key, source, target, **kwargs):
        return dict(id=key, source_id=source, target_id=target, evidence_ids=["E"], **kwargs)

    return dict(
        schema_version=2, id="demo", name="Demo",
        participants=[dict(id=p, name=p) for p in "AB"],
        evidence=[dict(id="E", source="fixture", status="OBSERVED")],
        nodes=[node("done", "end"), node("branch", "exclusiveGateway"),
               node("send", "sendTask"), node("begin", "start"),
               node("receive", "messageStart", "B"), node("finish", "end", "B")],
        sequence_flows=[edge("s1", "begin", "branch"),
                        edge("s2", "branch", "send", condition="accepted"),
                        edge("s3", "branch", "done", default=True),
                        edge("s4", "send", "done"), edge("s5", "receive", "finish")],
        message_flows=[edge("m", "send", "receive")],
    )


def test_order_is_not_sequence(graph):
    first = ProcessModelV2.model_validate(graph)
    graph["nodes"].reverse()
    second = ProcessModelV2.model_validate(graph)
    assert first.sequence_flows == second.sequence_flows
    assert first.coverage == second.coverage == "PARTIAL"


@pytest.mark.parametrize("group,index,changes", [
    ("participants", 0, {"id": "B"}),
    ("nodes", 0, {"id": "E"}),
    ("nodes", 0, {"type": "invalid"}),
    ("nodes", 0, {"participant_id": "missing"}),
    ("nodes", 0, {"evidence_ids": []}),
    ("nodes", 0, {"name": "  "}),
    ("evidence", 0, {"extra": True}),
    ("message_flows", 0, {"id": "s1"}),
    ("message_flows", 0, {"target_id": "send"}),
    ("message_flows", 0, {"source_id": "branch"}),
    ("message_flows", 0, {"target_id": "missing"}),
    ("sequence_flows", 0, {"target_id": "receive"}),
    ("sequence_flows", 0, {"source_id": "done"}),
    ("sequence_flows", 1, {"target_id": "begin"}),
    ("sequence_flows", 1, {"evidence_ids": ["missing"]}),
    ("sequence_flows", 1, {"default": True}),
    ("sequence_flows", 1, {"default": True, "condition": None}),
    ("sequence_flows", 0, {"condition": "x"}),
])
def test_invalid_graph(graph, group, index, changes):
    graph[group][index].update(changes)
    with pytest.raises(ValidationError):
        ProcessModelV2.model_validate(graph)


@pytest.mark.parametrize("suffix", [".json", ".toon"])
def test_cli_and_legacy_boundary(graph, tmp_path, suffix):
    path = tmp_path / ("candidate" + suffix)
    path.write_text(dump_process_model(ProcessModelV2.model_validate(graph), path), encoding="utf-8")
    assert run(build_parser().parse_args(["validate-model", "--model", str(path)])) == 0
    with pytest.raises(ValidationError, match="v1 workflow"):
        load_process_model(path)


def test_contract_and_schema(graph):
    path = Path(__file__).resolve().parents[3] / "schemas/process-model-v2.schema.json"
    assert json.loads(path.read_text(encoding="utf-8")) == ProcessModelV2.model_json_schema()
    with pytest.raises(ValidationError):
        ProcessModelV2.model_validate(dict(graph, activities=[]))


def test_technical_artifacts(graph):
    graph["artifacts"] = [dict(id="code", type="java", name="Publisher",
                               class_name="demo.Publisher", method="send", evidence_ids=["E"])]
    graph["nodes"][2]["artifact_ids"] = ["code"]
    graph["message_flows"][0]["artifact_ids"] = ["code"]
    model = ProcessModelV2.model_validate(graph)
    assert model.artifacts[0].method == "send"
    for changes in ({"id": "E"}, {"id": "unknown"}, {"type": "other"},
                    {"evidence_ids": ["unknown"]}, {"unsupported": 1}):
        with pytest.raises(ValidationError):
            ProcessModelV2.model_validate(dict(graph, artifacts=[dict(graph["artifacts"][0], **changes)]))


@pytest.mark.parametrize("change,reason", [
    (lambda g: g.update(status="APPROVED"), "DRAFT"),
    (lambda g: g["nodes"][0].update(type="task"), "Missing end"),
    (lambda g: g["nodes"][3].update(type="task"), "Missing start"),
    (lambda g: g["message_flows"].clear(), "requires a message"),
    (lambda g: g["sequence_flows"][1].pop("condition"), "unguarded"),
    (lambda g: g["sequence_flows"].pop(3), "cannot reach end"),
    (lambda g: g["sequence_flows"].pop(0), "unreachable"),
    (lambda g: g["participants"].append(dict(id="C", name="Empty")), "Missing start"),
])
def test_graph_invariants(graph, change, reason):
    change(graph)
    with pytest.raises(ValidationError, match=reason):
        ProcessModelV2.model_validate(graph)


def test_loop_requires_exit(graph):
    graph["sequence_flows"][3]["target_id"] = "branch"
    ProcessModelV2.model_validate(graph)
    graph["sequence_flows"][2]["source_id"] = "begin"
    graph["sequence_flows"][2].pop("default")
    with pytest.raises(ValidationError, match="cannot reach end"):
        ProcessModelV2.model_validate(graph)


def test_circular_message_triggers(graph):
    graph["nodes"][3]["type"] = "messageStart"
    graph["message_flows"].append(dict(id="return", source_id="finish", target_id="begin",
                                       evidence_ids=["E"]))
    with pytest.raises(ValidationError, match="Untriggerable"):
        ProcessModelV2.model_validate(graph)


def test_duplicate_sequence(graph):
    graph["sequence_flows"].append(dict(graph["sequence_flows"][0], id="another"))
    with pytest.raises(ValidationError, match="duplicate sequence"):
        ProcessModelV2.model_validate(graph)
