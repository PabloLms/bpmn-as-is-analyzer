import json
import logging
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from as_is_analyzer import graph_enrichment


def test_missing_graph_environment_is_visible_and_does_not_run(tmp_path, monkeypatch):
    monkeypatch.setattr(graph_enrichment.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    result = graph_enrichment.enrich_case_with_graph(tmp_path, ["service"], tmp_path / "catalog", tmp_path)
    assert result.status == "UNAVAILABLE"


@pytest.mark.parametrize("projects,services,expected_status,expected,expected_severity", [
    ([{"index_exit_code": 1}], ["service"], "FAILED", "ningún servicio", None),
    ([{"index_exit_code": 0, "queries": [{"resolution_status": "RESOLVED_UNIQUE", "callees_exit_code": 1}]}], ["service"], "PARTIAL", "1 consultas incompletas", "WARNING"),
        ([{"service_id": "service", "index_exit_code": 0, "queries": [{"resolution_status": "RESOLVED_UNIQUE", "callees_exit_code": 0, "callees_output_status": "PARSED"}]},
            {"service_id": "consumer", "index_exit_code": 0, "queries": []}], ["service", "consumer"], "PARTIAL", "consumer", "INFO"),
])
def test_enrichment_invokes_isolated_tool_and_reports_partial_index(tmp_path, monkeypatch, projects, services, expected_status, expected, expected_severity):
    case = tmp_path / "case-1"
    case.mkdir()
    (case / "manifest.json").write_text(json.dumps({"case_id": case.name}), encoding="utf-8")
    python = tmp_path / ".venv-cgr" / ("Scripts/python.exe" if graph_enrichment.os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.touch()
    script = tmp_path / "engine" / "src" / "as_is_analyzer" / "cgr_worker.py"
    script.parent.mkdir(parents=True)
    script.touch()
    work = tmp_path / "graph"
    report = graph_enrichment.graph_workspace(work, case.name) / "graph-report.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"projects": projects}), encoding="utf-8")
    monkeypatch.setenv("CGR_WORK_ROOT", str(work))
    monkeypatch.setattr(graph_enrichment, "_ripgrep_directory", lambda: tmp_path)
    calls = []

    def fake_graph(command, *args):
        calls.append(command)
        return graph_enrichment.GraphProcessResult(0, "reporte preparado")

    def fake_run(command, **kwargs):
        calls.append(command)
        (case / "graph-context.toon").touch()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(graph_enrichment, "_run_graph_process", fake_graph)
    monkeypatch.setattr(graph_enrichment.subprocess, "run", fake_run)
    result = graph_enrichment.enrich_case_with_graph(case, services, tmp_path / "catalog", tmp_path)
    assert result.status == expected_status
    assert result.severity == expected_severity
    assert calls[0][-2:] == ["--service", services[-1]]
    assert calls[0][calls[0].index("--java-frontend") + 1] == "heuristic"
    assert "--attach-report" in calls[1]
    assert expected in result.message


def test_enrichment_passes_selected_java_frontend(tmp_path, monkeypatch):
    case = tmp_path / "case-1"
    case.mkdir()
    (case / "manifest.json").write_text(json.dumps({"case_id": case.name}), encoding="utf-8")
    python = tmp_path / ".venv-cgr" / ("Scripts/python.exe" if graph_enrichment.os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.touch()
    script = tmp_path / "engine" / "src" / "as_is_analyzer" / "cgr_worker.py"
    script.parent.mkdir(parents=True)
    script.touch()
    report = graph_enrichment.graph_workspace(tmp_path / "graph", case.name) / "graph-report.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"projects": [{
        "service_id": "service", "index_exit_code": 0,
        "queries": [{"resolution_status": "RESOLVED_UNIQUE", "callees_exit_code": 0,
                     "callees_output_status": "PARSED"}],
    }]}), encoding="utf-8")
    monkeypatch.setenv("CGR_WORK_ROOT", str(tmp_path / "graph"))
    monkeypatch.setattr(graph_enrichment, "_ripgrep_directory", lambda: tmp_path)
    commands = []
    monkeypatch.setattr(graph_enrichment, "_run_graph_process", lambda command, *args: (
        commands.append(command) or graph_enrichment.GraphProcessResult(0, "reporte preparado")
    ))
    monkeypatch.setattr(graph_enrichment.subprocess, "run", lambda *args, **kwargs: (
        (case / "graph-context.toon").touch() or SimpleNamespace(returncode=0)
    ))

    result = graph_enrichment.enrich_case_with_graph(
        case, ["service"], tmp_path / "catalog", tmp_path, "javac"
    )

    assert result.status == "READY"
    assert commands[0][commands[0].index("--java-frontend") + 1] == "javac"


def test_failed_graph_does_not_attach_or_expose_raw_logs(tmp_path, monkeypatch):
    case = tmp_path / "case-1"
    case.mkdir()
    (case / "manifest.json").write_text(json.dumps({"case_id": case.name}), encoding="utf-8")
    python = tmp_path / ".venv-cgr" / ("Scripts/python.exe" if graph_enrichment.os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.touch()
    script = tmp_path / "engine" / "src" / "as_is_analyzer" / "cgr_worker.py"
    script.parent.mkdir(parents=True)
    script.touch()
    monkeypatch.setattr(graph_enrichment, "_ripgrep_directory", lambda: tmp_path)
    monkeypatch.setattr(graph_enrichment, "_run_graph_process", lambda *args: graph_enrichment.GraphProcessResult(2, "indexando service", "ValueError"))
    monkeypatch.setattr(graph_enrichment.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=2, stdout="", stderr="private-secret",
    ))
    result = graph_enrichment.enrich_case_with_graph(case, ["service"], tmp_path / "catalog", tmp_path)
    assert result.status == "FAILED"
    assert "indexando service" in result.message
    assert "ValueError" in result.message
    assert "private-secret" not in result.message
    assert not (case / "graph-context.toon").exists()


def test_process_logs_only_valid_progress_and_omits_raw_output(tmp_path, caplog):
    event = {"event": "index_start", "service_id": "service", "index": 1, "total": 1}
    program = (
        "import json; "
        f"print('AS_IS_CGR_EVENT ' + json.dumps({event!r}), flush=True); "
        "print('private-secret', flush=True); "
        "print('AS_IS_CGR_EVENT ' + json.dumps({'event': [], 'message': 'private-secret'}), flush=True)"
    )
    with caplog.at_level("DEBUG", logger="as_is_analyzer.graph_enrichment"):
        result = graph_enrichment._run_graph_process(
            [sys.executable, "-u", "-c", program], tmp_path, os.environ.copy(), 10, ["service"],
        )
    assert result.returncode == 0
    assert "indexando service" in caplog.text
    assert "private-secret" not in caplog.text


def test_process_reports_sanitized_worker_progress(tmp_path):
    event = {
        "event": "symbol_done", "service_id": "service", "index": 2, "total": 4,
        "service_index": 3, "service_total": 7, "status": "RESOLVED_UNIQUE",
        "private": "must not escape",
    }
    program = f"import json; print('AS_IS_CGR_EVENT ' + json.dumps({event!r}), flush=True)"
    progress = []

    result = graph_enrichment._run_graph_process(
        [sys.executable, "-u", "-c", program], tmp_path, os.environ.copy(), 10,
        ["service"], progress.append,
    )

    assert result.returncode == 0
    assert progress == [{
        "event": "symbol_done", "service_id": "service", "index": 2, "total": 4,
        "service_index": 3, "service_total": 7, "status": "RESOLVED_UNIQUE",
    }]


def test_process_emits_progress_before_worker_exits(tmp_path, monkeypatch):
    event = {"event": "index_start", "service_id": "service", "index": 1, "total": 1}
    program = f"import json,sys; print('AS_IS_CGR_EVENT ' + json.dumps({event!r}), flush=True); sys.stdin.readline()"
    original_popen = subprocess.Popen
    processes = []
    progress_seen = threading.Event()
    result = []

    def popen(*args, **kwargs):
        process = original_popen(*args, stdin=subprocess.PIPE, **kwargs)
        processes.append(process)
        return process

    class ProgressHandler(logging.Handler):
        def emit(self, record):
            if "indexando service" in record.getMessage():
                progress_seen.set()

    logger = logging.getLogger("as_is_analyzer.graph_enrichment")
    handler = ProgressHandler()
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    monkeypatch.setattr(graph_enrichment.subprocess, "Popen", popen)
    thread = threading.Thread(target=lambda: result.append(graph_enrichment._run_graph_process(
        [sys.executable, "-u", "-c", program], tmp_path, os.environ.copy(), 10, ["service"],
    )))
    try:
        thread.start()
        assert progress_seen.wait(5)
        assert thread.is_alive()
        processes[0].stdin.write("\n")
        processes[0].stdin.flush()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert result[0].returncode == 0
    finally:
        if processes and processes[0].poll() is None:
            processes[0].kill()
        thread.join(timeout=5)
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def test_process_logs_heartbeat_while_waiting(tmp_path, monkeypatch, caplog):
    class Process:
        stdout = []
        waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("cgr", timeout)
            return 0

    monkeypatch.setattr(graph_enrichment.subprocess, "Popen", lambda *args, **kwargs: Process())
    with caplog.at_level("INFO", logger="as_is_analyzer.graph_enrichment"):
        assert graph_enrichment._run_graph_process(["cgr"], tmp_path, {}, 30, ["service"]).returncode == 0
    assert "cgr sigue activo" in caplog.text


def test_process_stops_on_timeout(tmp_path, caplog):
    with caplog.at_level("ERROR", logger="as_is_analyzer.graph_enrichment"):
        with pytest.raises(subprocess.TimeoutExpired):
            graph_enrichment._run_graph_process(
                [sys.executable, "-c", "import threading; threading.Event().wait(5)"],
                tmp_path, os.environ.copy(), 0.1, ["service"],
            )
    assert "agotó el tiempo" in caplog.text

@pytest.mark.skipif(os.name == "nt", reason="Linux execute permission")
@pytest.mark.parametrize("machine,arch", [("x86_64", "x64"), ("aarch64", "arm64")])
def test_linux_desktop_finds_executable_in_vscode(tmp_path, monkeypatch, machine, arch):
    monkeypatch.setattr(graph_enrichment.platform, "system", lambda: "Linux")
    monkeypatch.setattr(graph_enrichment.platform, "machine", lambda: machine)
    monkeypatch.setattr(graph_enrichment, "_LINUX_CODE_ROOTS", (tmp_path,))
    monkeypatch.setenv("PATH", str(tmp_path))
    binary = tmp_path / "resources/app/node_modules.asar.unpacked/@vscode/ripgrep-universal/bin" / f"linux-{arch}" / "rg"
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert graph_enrichment._ripgrep_directory() is None
    binary.chmod(0o755)
    assert graph_enrichment._ripgrep_directory() == binary.parent
    native = tmp_path / "rg"
    native.touch(mode=0o755)
    assert graph_enrichment._ripgrep_directory() == tmp_path
