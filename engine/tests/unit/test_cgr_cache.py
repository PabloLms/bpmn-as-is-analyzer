import os
import hashlib
import json
import shutil
import sqlite3
import stat
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from as_is_analyzer.cgr_cache import ignored_replica_names, list_registered_indices, obtain_index, source_fingerprint


def test_fingerprint_detects_content_new_files_and_deletions(tmp_path):
    source = tmp_path / "Service.java"
    source.write_text("class One {}", encoding="utf-8")
    original = source_fingerprint(tmp_path)
    original_times = source.stat()
    source.write_text("class Two {}", encoding="utf-8")
    os.utime(source, ns=(original_times.st_atime_ns, original_times.st_mtime_ns))
    changed = source_fingerprint(tmp_path)
    assert changed != original
    added = tmp_path / "New.java"
    added.write_text("class New {}", encoding="utf-8")
    assert source_fingerprint(tmp_path) != changed
    added.unlink()
    assert source_fingerprint(tmp_path) == changed
    source.unlink()
    assert source_fingerprint(tmp_path) != changed


def test_fingerprint_ignores_sensitive_files_and_build_outputs(tmp_path):
    (tmp_path / "Service.java").write_text("class Service {}", encoding="utf-8")
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    baseline = source_fingerprint(tmp_path)
    (tmp_path / ".env").write_text("sensitive", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "Generated.java").write_text("class Generated {}", encoding="utf-8")
    assert source_fingerprint(tmp_path) == baseline
    (tmp_path / "pom.xml").write_text("<project><version>2</version></project>", encoding="utf-8")
    assert source_fingerprint(tmp_path) != baseline


def test_replica_excludes_windows_reparse_points_even_without_is_junction(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "lstat", lambda self: SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400))
    assert ignored_replica_names(str(tmp_path), ["junction"]) == {"junction"}


def _builder(source, calls, service_id="service"):
    def build(directory, project_name, fingerprint):
        calls.append(fingerprint)
        mirror_name = hashlib.sha256(service_id.encode("utf-8")).hexdigest()[:12]
        mirror = directory / "r" / mirror_name
        shutil.copytree(source, mirror, ignore=ignored_replica_names)
        with closing(sqlite3.connect(directory / "graph.sqlite")) as connection:
            connection.execute("CREATE TABLE cgr_nodes (label TEXT, key TEXT)")
            connection.execute("INSERT INTO cgr_nodes VALUES (?, ?)", ("Project", project_name))
            connection.commit()
        return mirror
    return build


def test_index_reused_and_rebuilt_for_source_or_engine_changes(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    java = source / "Service.java"
    java.write_text("class One {}", encoding="utf-8")
    calls = []
    build = _builder(source, calls)
    first = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    second = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    assert first.status == "BUILT"
    assert second.status == "REUSED"
    assert first.directory == second.directory
    assert len(calls) == 1
    java.write_text("class Two {}", encoding="utf-8")
    changed = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    updated_engine = obtain_index(tmp_path / "cache", "service", source, "engine-2", build)
    assert changed.status == updated_engine.status == "BUILT"
    assert len({first.directory, changed.directory, updated_engine.directory}) == 3
    assert len(calls) == 3


def test_failed_or_changed_build_is_not_published(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    java = source / "Service.java"
    java.write_text("class One {}", encoding="utf-8")
    calls = []
    build = _builder(source, calls)

    def changing_build(directory, project_name, fingerprint):
        mirror = build(directory, project_name, fingerprint)
        java.write_text("class Two {}", encoding="utf-8")
        return mirror

    with pytest.raises(ValueError, match="changed while"):
        obtain_index(tmp_path / "cache", "service", source, "engine-1", changing_build)
    assert not list((tmp_path / "cache").rglob("metadata.json"))
    recovered = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    assert recovered.status == "BUILT"
    assert len(calls) == 2


def test_invalid_metadata_or_replica_is_not_reused(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Service.java").write_text("class One {}", encoding="utf-8")
    calls = []
    build = _builder(source, calls)
    first = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    metadata_path = first.directory / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["mirror_name"] = "../../outside"
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    second = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    assert second.status == "BUILT"
    assert second.directory != first.directory
    assert len(calls) == 2


def test_corrupt_database_is_not_reused(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Service.java").write_text("class One {}", encoding="utf-8")
    calls = []
    build = _builder(source, calls)
    first = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    (first.directory / "graph.sqlite").write_bytes(b"corrupt")
    second = obtain_index(tmp_path / "cache", "service", source, "engine-1", build)
    assert second.status == "BUILT"
    assert second.directory != first.directory
    assert len(calls) == 2


def test_list_indices_includes_only_published_valid_metadata(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Service.java").write_text("class One {}", encoding="utf-8")
    root = tmp_path / "cache"
    index = obtain_index(root, "service", source, "engine-1", _builder(source, []))
    incomplete = root / "i" / "incomplete"
    incomplete.mkdir()
    (incomplete / "metadata.json").write_text("not-json", encoding="utf-8")
    entries = list_registered_indices(root)
    assert len(entries) == 1
    assert entries[0]["service_id"] == "service"
    assert entries[0]["cache_key"] == index.cache_key
    assert entries[0]["status"] == "REGISTERED"
    (index.directory / "graph.sqlite").unlink()
    assert list_registered_indices(root)[0]["status"] == "MISSING_DATABASE"


def test_concurrent_cases_share_only_completed_index(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Service.java").write_text("class One {}", encoding="utf-8")
    calls = []
    build = _builder(source, calls)
    entered = threading.Event()
    release = threading.Event()
    results = []
    errors = []

    def blocking_build(*args):
        entered.set()
        assert release.wait(5)
        return build(*args)

    def run():
        try:
            results.append(obtain_index(tmp_path / "cache", "service", source, "engine-1", blocking_build))
        except Exception as error:
            errors.append(error)

    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    try:
        assert entered.wait(5)
        second.start()
    finally:
        release.set()
        first.join(10)
        if second.ident:
            second.join(10)
    assert not first.is_alive() and not second.is_alive()
    assert not errors
    assert len(calls) == 1
    assert {result.status for result in results} == {"BUILT", "REUSED"}
    assert len({result.directory for result in results}) == 1