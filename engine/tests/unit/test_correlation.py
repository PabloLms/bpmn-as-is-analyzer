import json

from as_is_analyzer.correlation import correlation_report, families
from as_is_analyzer.ingestion.dynatrace import TraceRecord, correlate_feign_exchanges, read_dynatrace


def event(row, response=False, **fields):
    values = dict(trace_id="a", span_id="s", service="caller", source_file="a.csv", source_row=row,
                  timestamp="2026-01-01T00:00:00Z")
    values.update(fields)
    kind = "feign_response" if response else "feign_request"
    return TraceRecord(**values, event={"kind": kind, "client": "Client", "method": "send",
                                       "http_status": 200 if response else None})


def test_equal_time_concurrent_repetitions_and_orphans():
    rows = [event(1), event(2), event(3, True), event(4, True), event(5, True, trace_id="b")]
    calls = correlate_feign_exchanges(rows)
    report = correlation_report(rows, calls)
    assert len(calls) == 2
    assert report["summary"]["unresolved"] == {"AMBIGUOUS": 2, "ORPHAN": 1}
    assert report["summary"]["duplicates"] == 0
    assert all(not call["response"]["source_rows"] for call in calls)
    assert report == correlation_report(rows[::-1], correlate_feign_exchanges(rows[::-1]))


def test_no_cross_family_join_and_native_only_match(tmp_path):
    source = tmp_path / "trace.json"
    source.write_text(json.dumps([{"dt.trace_id": "a", "dt.span_id": "s", "dt.parent_span_id": "missing"}]))
    native, = read_dynatrace([source])
    assert families(native)["application"][:2] == (None, None)
    assert correlation_report([native], [])["summary"]["parent_counts"] == {"ORPHAN": 1}
    native.event = event(1).event
    assert not correlate_feign_exchanges([native, event(2, True)])[0]["response"]["source_rows"]
    response = event(2, True, trace_id=None, span_id=None, dynatrace_trace_id="a", dynatrace_span_id="s")
    assert correlate_feign_exchanges([native, response])[0]["response"]["source_rows"] == [2]


def test_sequential_retries_cross_file_id_conflicts_and_parent_isolation():
    rows = [event(i, i % 2 == 0, timestamp=f"2026-01-01T00:00:0{i}Z") for i in range(1, 5)]
    rows[1].source_file = "other.csv"
    rows[3].parent_span_id = "parent"
    rows.append(event(5, True, trace_id="conflict", span_id="parent"))
    exchanges = correlate_feign_exchanges(rows)
    assert [e["response"]["source_rows"] for e in exchanges] == [[2], [4]]
    assert exchanges[0]["response"]["references"][0]["source_file"] == "other.csv"
    report = correlation_report(rows, exchanges)
    assert report["summary"]["parent_counts"]["ORPHAN"] == 1
    assert report["summary"]["unresolved"]["ORPHAN"] == 1


def test_reimport_and_equal_rows_keep_distinct_references(tmp_path):
    path = tmp_path / "records.json"
    path.write_text(json.dumps([{"traceId": "a", "spanId": "s"}] * 2))
    rows = read_dynatrace([path, path])
    report = correlation_report(rows, [])
    assert len(rows) == 4 and len(report["events"]) == 2
    assert len(report["duplicates"]) == 2
    assert report["summary"]["parent_counts"] == {"UNKNOWN": 2}
    assert report["events"][0]["origin"]["sha256"]


def test_extra_response_cannot_replace_observed_response():
    rows = [event(1), event(2, True), event(3, True)]
    calls = correlate_feign_exchanges(rows)
    assert calls[0]["response"]["source_rows"] == [2]
    assert correlation_report(rows, calls)["unresolved"][0]["origin"]["source_row"] == 3


def test_tied_time_never_uses_position_as_causal_evidence():
    rows = [event(1), event(2, True), event(3)]
    calls = correlate_feign_exchanges(rows)
    assert len(calls) == 2
    assert correlation_report(rows, calls)["summary"]["unresolved"] == {"AMBIGUOUS": 1}


def test_only_use_attempt_with_compatible_identifiers(tmp_path):
    rows = [event(1, request_id="x", attempt=0), event(2, request_id="x", attempt=1),
            event(3, True, request_id="x", attempt=1), event(4, True, request_id="x", attempt=0),
            event(5, True, request_id="y", attempt=0)]
    calls = correlate_feign_exchanges(rows)
    assert [call["response"]["source_rows"] for call in calls] == [[4], [3]]
    assert len(correlation_report(rows, calls)["retries"]) == 1
    path = tmp_path / "export.csv"
    path.write_text("requestId,retry.attempt\nfirst,0\nsecond,invalid\n", encoding="utf-8")
    parsed = read_dynatrace([path])
    assert [(row.request_id, row.attempt) for row in parsed] == [("first", 0), ("second", None)]


def test_reused_event_id_preserves_changed_event_and_missing_attempt():
    rows = [event(1, event_id="same", request_id="x", attempt=1),
            event(2, event_id="same", request_id="x", attempt=2), event(3, True, request_id="x")]
    calls = correlate_feign_exchanges(rows)
    assert len(calls) == 2
    result = correlation_report(rows, calls)
    assert result["summary"]["duplicates"] == 0
    assert result["summary"]["unresolved"] == {"AMBIGUOUS": 1}


def test_internal_epoch_and_export_provenance(tmp_path):
    from datetime import datetime, timezone

    source = tmp_path / "events.json"
    source.write_text(json.dumps([
        {"timestamp": local, "content": json.dumps({"timestamp": epoch})}
        for local, epoch in [
            ("2024-01-01 02:00:00", 1_704_067_200_000),
            ("2024-01-01T00:01:00+00:00", str(1_704_067_200_000)),
            ("2024-01-01T00:00:00Z", "bad"),
        ]
    ]))
    first, second, third = read_dynatrace([source])
    assert datetime.fromisoformat(first.timestamp) == datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert first.timestamp_original == "2024-01-01 02:00:00"
    assert first.timestamp_source == "content.timestamp"
    assert first.timestamp_wall_delta_ms == 7200000
    assert second.timestamp_conflict
    assert third.timestamp == "2024-01-01T00:00:00Z"


def test_auxiliary_evidence_requires_unique_span_and_operation():
    from as_is_analyzer.review.findings import auxiliary_links

    request = event(1).model_dump()
    detail = dict(request, source_row=2, event=dict(request["event"], kind="feign_detail"))
    response = event(3, True).model_dump()
    other = dict(detail, span_id="other")
    assert auxiliary_links([request, detail, response, other]) == {id(detail): request, id(response): request}
    assert not auxiliary_links([request, dict(request, source_row=5), detail, response])
    assert not auxiliary_links([request, dict(detail, service="other")])


def test_review_preserves_pending_ids_by_service_and_reason():
    from as_is_analyzer.review.agent_case import pending_groups

    facts = {uid: {"service": service} for uid, service in zip("abcd", ["one", "one", "two", "one"])}
    ledger = [dict(evidence_id=uid, reason="HTTP" if uid != "d" else "Tiempo", disposition="PENDING")
              for uid in facts]
    assert [ids for _, ids in pending_groups(ledger, facts)] == [["a", "b"], ["c"], ["d"]]


def test_ambiguous_feign_metadata_keeps_references_outside_bpmn():
    from as_is_analyzer.review.findings import Findings, from_telemetry
    from as_is_analyzer.review.case_graph import project_graph

    request = event(1, source_sha256="a" * 64).model_dump()
    detail = dict(request, source_row=3, event=dict(request["event"], kind="feign_detail"))
    orphan = dict(detail, source_row=4, span_id="other", event=dict(detail["event"], kind="feign_body_end"))
    findings = Findings("example")
    from_telemetry(findings, dict(observed_components=[dict(component="caller", service_id="caller")],
                                  dynatrace_traces=[dict(records=[request, dict(request, source_row=2), detail, orphan])],
                                  har_exchanges=[], route_matches=[]))
    facts = {f"Evidence{i}": dict(row, origin="trace") for i, row in enumerate(findings.rows)}
    graph, ledger = project_graph(dict(flow="example", environment="test"), facts, [])
    pending = {uid: fact for uid, fact in facts.items() if fact["kind"] == "feign_pending"}
    assert [fact["line"] for fact in pending.values()] == [3, 4]
    ambiguous, isolated = pending.values()
    assert "fila 1" in ambiguous["note"] and "fila 2" in ambiguous["note"]
    assert "ninguna" in isolated["note"]
    assert set(pending) <= {item.id for item in graph.evidence}
    assert set(pending) <= {row["evidence_id"] for row in ledger if row["disposition"] == "PENDING" and not row["elements"]}
    assert all(set(pending).isdisjoint(node.evidence_ids) for node in graph.nodes)


def test_soap_pair_requires_matching_scope_direction_and_time():
    from as_is_analyzer.ingestion.dynatrace_patterns import analyze_log_message
    from as_is_analyzer.review.findings import technical_context

    start = event(1, dynatrace_trace_id="trace", dynatrace_span_id="span").model_dump()
    start["event"] = analyze_log_message('handleRequest SOAPAction: "check"')
    end = dict(start, source_row=2, timestamp="2026-01-01T00:00:01Z",
               event=analyze_log_message("handleResponse"))
    calls, support = technical_context([start, end])
    assert calls == {id(start)}
    assert support[id(end)][0] == [start]
    for conflict in (dict(service="peer"), dict(dynatrace_trace_id=None), dict(dynatrace_span_id="other"),
                     dict(timestamp=start["timestamp"]), dict(event=dict(end["event"], operation="other"))):
        assert technical_context([start, dict(end, **conflict)]) == (set(), {})
    assert technical_context([start, dict(start), end]) == (set(), {})


def test_shared_diagnostics_keep_all_targets_and_unknown_logs_stay_pending():
    from as_is_analyzer.review.findings import Findings, from_telemetry
    from as_is_analyzer.review.case_graph import project_graph
    from as_is_analyzer.ingestion.dynatrace_patterns import analyze_log_message

    base = event(1, application_trace_id="trace", application_span_id="span",
                 dynatrace_trace_id="native", dynatrace_span_id="task", source_sha256="b" * 64).model_dump()
    rows = [dict(base, source_row=i, event=evt) for i, evt in enumerate([
        {"kind": "messaging", "action": "publish"},
        {"kind": "messaging", "action": "publish"},
        analyze_log_message("Published successfully"),
        analyze_log_message("unclassified"),
        {"kind": "structured_payload_omitted"},
        {"kind": "http_server_request", "http_method": "GET", "route": "/example"},
        {"kind": "idempotency_header_check", "header_present": False},
    ], 1)]
    findings = Findings("example")
    from_telemetry(findings, dict(observed_components=[dict(component="caller", service_id="caller")],
                                  dynatrace_traces=[dict(records=rows)], har_exchanges=[], route_matches=[]))
    facts = {f"Evidence{i}": dict(row, origin="trace") for i, row in enumerate(findings.rows)}
    graph, coverage = project_graph(dict(flow="example", environment="test"), facts, [])
    by_line = {facts[item["evidence_id"]].get("line"): item for item in coverage
               if facts[item["evidence_id"]]["kind"] != "gap"}
    assert by_line[3]["disposition"] == "GROUPED"
    assert by_line[3]["elements"] == by_line[1]["elements"] + by_line[2]["elements"]
    assert {node.id for node in graph.nodes if by_line[3]["evidence_id"] in node.evidence_ids} == set(by_line[3]["elements"])
    assert all(by_line[i]["disposition"] == "PENDING" and not by_line[i]["elements"] for i in (4, 5))
    assert by_line[7]["elements"] == by_line[6]["elements"]
    assert any("idempotencia" in row["reason"] and row["disposition"] == "PENDING" for row in coverage)
