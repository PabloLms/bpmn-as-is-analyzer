import sqlite3

import pytest

from as_is_analyzer.evidence_store import build_index, query
from as_is_analyzer.toon.codec import decode_toon


def test_snapshot_pagination_and_scopes(tmp_path):
    path = tmp_path / "evidence.sqlite"
    call = {"service": "a", "method_id": "A#run()", "source": "A.java", "line": 4}
    report = {"environment": "local", "static_calls": [call, call, dict(call, service="b")]}
    snapshot = build_index(report, path, "r1")
    assert build_index(report, path, "r1") == snapshot
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM payload").fetchone() == (2,)
    first = decode_toon(query(path, service="a", revision="r1", limit=1))
    assert first["omitted"] == first["next_offset"] == 1
    second = decode_toon(query(path, service="a", offset=1, snapshot=snapshot))
    assert first["records"][0]["id"] != second["records"][0]["id"]
    assert second["next_offset"] is None
    by_id = query(path, evidence_id=first["records"][0]["id"], symbol="A#run()",
                  environment="local", artifact="A.java")
    assert decode_toon(by_id)["records"] == first["records"]
    assert decode_toon(query(path, service="b", revision="r2"))["total"] == 0
    with pytest.raises(ValueError):
        build_index({}, path)
    assert query(path, service="a", revision="r1", limit=1) == query(path, service="a", limit=1)
    build_index(report, path, "r2")
    with pytest.raises(ValueError, match="snapshot"):
        query(path, snapshot=snapshot)


def test_character_budget_and_trace_privacy(tmp_path):
    path = tmp_path / "trace.sqlite"
    row = {"trace_id": "app", "dynatrace_trace_id": "dt", "span_id": "s1",
           "dynatrace_span_id": "s2", "message": "PRIVATE", "error": "PRIVATE"}
    build_index({"traces": [{"trace_id": "app", "records": [row, row]}]}, path)
    first = query(path, trace="dt", limit=1)
    assert query(path, trace="app", max_chars=len(first)) == first
    assert "PRIVATE" not in first and "s1" in first and "s2" in first
    with pytest.raises(ValueError, match="max_chars"):
        query(path, max_chars=len(first) - 1)
    assert not (tmp_path / "missing").exists()
    with pytest.raises(ValueError):
        query(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
