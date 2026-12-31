"""Synthetic catalog, source and telemetry. All case data lives under tmp_path."""
import csv
import json

import pytest
import yaml

from as_is_analyzer import case_runner
from as_is_analyzer.case_management import CaseMode, CaseRequest
from as_is_analyzer.code_analysis.java_logging import matches_message
from as_is_analyzer.graph_enrichment import GraphResult
from as_is_analyzer.review.agent_case import REPORT
from as_is_analyzer.review.refinement import read
from as_is_analyzer.review.workspace import validate_case


@pytest.fixture
def sample_app(tmp_path, monkeypatch):
    monkeypatch.setattr(case_runner, "enrich_case_with_graph", lambda *args: GraphResult("READY", "test"))
    repo = tmp_path / "example"
    source = repo / "src/main/java/demo/Entry.java"
    source.parent.mkdir(parents=True)
    source.write_text('''package demo;
@RestController class Entry {
    @PostMapping("/example") void run(String key) { inspect(key); }
    @Profile("uat") void inspect(String key) {
        log.info("Checking example {}", key);
        log.debug("Building example " + key);
        logger.warn("Duplicate template {}", key);
        logger.warn("Duplicate template {}", key);
    }
    @Profile("prod") void prod(String key) { log.info("Checking example {}", key); }
    // log.info("Checking example {}", key);
    @Autowired RemoteClient remote;
    @Profile("uat") void sendItem(String key) { log.info("Posting example {}", key); remote.send(key); }
    @PostMapping("/items") void send(String key) { sendItem(key); }
}
@FeignClient(name="inventory") interface RemoteClient {
    @PostMapping("/items") void send(String key);
}''')
    config = tmp_path / "application-uat.yml"
    config.write_text("spring:\n  profiles:\n    active: uat\n")
    catalog = tmp_path / "microservices.yml"
    data = tmp_path / "trace.csv"
    header = ["component", "content.traceId", "content.spanId", "timestamp",
              "content.logger.name", "content.message", "loglevel"]

    def analyze(events, environment="uat", profiles=None, alias="sample-api"):
        selected = {"config_files": [str(config)]} if profiles is None else {"profiles": profiles}
        catalog.write_text(yaml.safe_dump({"services": [{
            "service_id": "sample", "display_name": "Sample", "aliases": ["sample-api"],
            "repository_path": str(repo), "environments": {"uat": selected},
        }, {
            "service_id": "inventory", "display_name": "Inventory", "repository_path": str(tmp_path / "inventory"),
            "environments": {"uat": {"profiles": ["uat"]}},
        }]}))
        with data.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(header)
            for idx, (logger, message, level, span) in enumerate(events):
                writer.writerow([alias, "trace", span, f"2026-01-01T00:00:0{idx}Z", logger, message, level])
        request = CaseRequest(mode=CaseMode.DYNATRACE_ONLY, environment=environment, dynatrace_paths=[data])
        manifest, folder = case_runner.run_case(request, work_root=tmp_path / "work", catalog_path=catalog, prepare_v2=True)
        evidence = read(folder / manifest.artifacts["evidence"])
        assert "z" * 185 not in json.dumps(evidence)
        logs = [r["event"]["java_log"] for t in evidence["dynatrace_traces"] for r in t["records"]
                if r["event"].get("kind") == "application_log"]
        facts = {r["id"]: r for r in read(folder / "analysis/findings.toon")}
        graph, _ = validate_case(folder)
        coverage = {facts[item["evidence_id"]]["line"]: item for item in read(folder / "analysis/coverage.toon")
                    if facts[item["evidence_id"]]["kind"] in {"context_log", "log_pending", "entry", "feign"}}
        return logs, coverage, graph, (folder / REPORT).read_text()

    return analyze


ENTRY = ("DispatcherServlet", "POST '/example', parameters={}", "INFO", "span")
CHECK = ("demo.Entry", "Checking example item", "INFO", "span")


def test_yaml_profile_and_java_calls_support_one_observed_entry(sample_app):
    argument = "z" * 185
    logs, coverage, graph, report = sample_app([
        ENTRY, ("demo.Entry", "Checking example " + argument, "INFO", "span"),
        ("Entry", "Building example item", "DEBUG", "span"),
        ("demo.Entry", "Duplicate template item", "WARN", "span"),
        ("demo.Entry", "Checking example item", "INFO", "another"),
        ("demo.Entry", "Checking example item", "DEBUG", "span"),
    ])
    assert [r["status"] for r in logs] == ["CORRELATED", "CORRELATED", "AMBIGUOUS_SITE", "SITE_ONLY", "NO_SITE"]
    assert logs[0]["profiles"] == ["uat"] and logs[0]["profile_source"] == "SPRING_CONFIG"
    assert logs[0]["method"] == "inspect" and logs[0]["line"] == 5
    assert logs[0]["environment"] == "uat" and logs[0]["service_id"] == "sample"
    assert logs[2]["candidate_count"] == 2
    assert coverage[3]["elements"] == coverage[4]["elements"] == coverage[2]["elements"]
    assert all(coverage[n]["disposition"] == "PENDING" for n in (5, 6, 7))
    assert logs[0]["fingerprint"] in report and "Entry.java:5" in report
    assert len([n for n in graph.nodes if n.type == "serviceTask"]) == 1
    assert argument not in report + json.dumps(logs)
    assert "Checking example" not in json.dumps(logs)


def test_repeated_requests_and_inactive_profile_preserve_pending(sample_app):
    logs, coverage, _, _ = sample_app([ENTRY, ENTRY, CHECK], profiles=["uat"])
    assert logs[0]["status"] == "AMBIGUOUS_OPERATION"
    assert coverage[4]["disposition"] == "PENDING"
    logs, coverage, _, _ = sample_app([ENTRY, CHECK], profiles=["other"])
    assert logs[0]["status"] == "NO_SITE"
    assert coverage[3]["disposition"] == "PENDING"


def test_missing_environment_and_unknown_component_stay_pending(sample_app):
    for options, status in (({"environment": "missing"}, "UNRESOLVED_PROFILE"),
                            ({"alias": "unknown"}, "UNRESOLVED_COMPONENT")):
        logs, coverage, _, _ = sample_app([ENTRY, CHECK], **options)
        assert logs[0]["status"] == status
        assert coverage[3]["disposition"] == "PENDING"


def test_outbound_contract_uses_catalog_and_preserves_retries(sample_app):
    client = ("RemoteClient", "[RemoteClient#send] ---> POST http://inventory/items HTTP/1.1", "INFO", "out")
    detail = ("demo.Entry", "Posting example item", "INFO", "out")
    logs, coverage, _, _ = sample_app([detail, client], profiles=["uat"])
    assert logs[0]["status"] == "CORRELATED" and logs[0]["operation_kind"] == "feign_request"
    assert coverage[2]["elements"] and coverage[2]["elements"] == coverage[3]["elements"]
    logs, coverage, _, _ = sample_app([detail, client, client], profiles=["uat"])
    assert logs[0]["status"] == "AMBIGUOUS_OPERATION"
    assert coverage[2]["disposition"] == "PENDING"


def test_source_snapshot_must_be_stable(sample_app, monkeypatch):
    revisions = iter(["a" * 64, "b" * 64])
    monkeypatch.setattr(case_runner, "_verified_source_fingerprint", lambda path: next(revisions))
    logs, coverage, _, _ = sample_app([ENTRY, CHECK])
    assert logs[0]["status"] == "UNVERIFIED_SOURCE"
    assert coverage[3]["disposition"] == "PENDING"


def test_missing_identifiers_or_logger_cannot_be_replaced_by_time(sample_app):
    logs, coverage, _, _ = sample_app([ENTRY, (*CHECK[:3], ""), ("", CHECK[1], "INFO", "span")])
    assert [log["status"] for log in logs] == ["SITE_ONLY", "MISSING_LOG_METADATA"]
    assert all(coverage[row]["disposition"] == "PENDING" for row in (3, 4))


def test_site_only_keeps_the_line_and_cannot_join_an_unrelated_route(sample_app):
    logs, coverage, _, report = sample_app([ENTRY, ("demo.Entry", "Posting example item", "INFO", "span")])
    assert logs[0]["status"] == "SITE_ONLY"
    assert coverage[3]["disposition"] == "PENDING"
    assert "sendItem" in report and "Entry.java:" in report
    assert "target_row" not in logs[0]


def test_template_matching_requires_order_and_fixed_ends():
    assert matches_message(["Item ", " for ", " done"], "Item a for b done")
    assert not matches_message(["Item ", " for ", " done"], "Item b done")
    assert not matches_message(["abc", "bc"], "abc")
    assert not matches_message(["Done"], "Done later")
