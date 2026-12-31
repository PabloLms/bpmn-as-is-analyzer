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
