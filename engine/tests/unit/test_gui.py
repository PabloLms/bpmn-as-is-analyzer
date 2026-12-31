import json
import logging
import os
from types import SimpleNamespace

import pytest
import tkinter as tk
import ttkbootstrap as bootstrap
import yaml

from as_is_analyzer import gui
from as_is_analyzer.case_management import CaseManifest, CaseMode
from as_is_analyzer.microservice_catalog import EnvironmentConfig, MicroserviceCatalog, MicroserviceConfig
from as_is_analyzer.project_setup import github_status, install_github, prepare_github
from datetime import datetime, timezone


@pytest.fixture
def window(monkeypatch, tmp_path):
    monkeypatch.setenv("AS_IS_PROJECT_DIR", str(tmp_path / "project"))
    (tmp_path / "src/main/java").mkdir(parents=True)
    catalog_path = gui.catalog_file()
    catalog_path.parent.mkdir(parents=True)
    catalog_path.write_text(yaml.safe_dump({"services": [{
        "service_id": "service", "display_name": "Service", "repository_path": str(tmp_path),
        "environments": {"uat": {"profiles": ["uat"]}},
    }]}), encoding="utf-8")
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **kwargs: pytest.fail("Unexpected directory prompt"))
    # ttkbootstrap caches the first Tcl interpreter globally across Window instances.
    # A new test window needs its own live style builder for runtime theme changes.
    from ttkbootstrap.publisher import Publisher
    Publisher.clear_subscribers()
    bootstrap.Style.instance = None
    try:
        root = bootstrap.Window(themename=gui.DARK_THEME)
    except tk.TclError:
        pytest.skip("Tk no dispone de pantalla")
    analyzer = gui.AnalyzerWindow(root)
    root.update()
    try:
        yield analyzer
    finally:
        root.destroy()
        Publisher.clear_subscribers()
        bootstrap.Style.instance = None


def test_console_logging_is_configured_once_and_shows_all_levels(monkeypatch, capsys):
    logger = logging.getLogger("as_is_analyzer")
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    monkeypatch.setenv("AS_IS_LOG_LEVEL", "DEBUG")
    gui.configure_console_logging()
    gui.configure_console_logging()
    assert len(logger.handlers) == 1
    logger.debug("debug-test")
    logger.info("info-test")
    logger.error("error-test")
    output = capsys.readouterr().err
    assert "debug-test" in output
    assert "info-test" in output
    assert "error-test" in output


@pytest.mark.parametrize("result", [False, True])
def test_project_open_respects_github_decision(monkeypatch, tmp_path, result):
    events = []
    monkeypatch.setenv("AS_IS_PROJECT_DIR", "previous")
    monkeypatch.delenv("CGR_WORK_ROOT", raising=False)
    chooser = gui.ProjectChooser.__new__(gui.ProjectChooser)
    chooser.root = object()
    chooser.frame = SimpleNamespace(destroy=lambda: events.append("destroy"))
    chooser.directory = lambda: tmp_path

    def activate(directory):
        os.environ["AS_IS_PROJECT_DIR"] = str(directory)
        os.environ["CGR_WORK_ROOT"] = str(directory / "indices")
        return directory

    monkeypatch.setattr(gui, "activate_project", activate)
    monkeypatch.setattr(gui, "prepare_github", lambda project, choose: result)
    monkeypatch.setattr(gui, "AnalyzerWindow", lambda root: events.append("open"))
    chooser.start()
    assert events == (["destroy", "open"] if result else [])
    assert os.environ["AS_IS_PROJECT_DIR"] == (str(tmp_path) if result else "previous")
    if not result:
        assert "CGR_WORK_ROOT" not in os.environ


@pytest.mark.parametrize("button,expected", [("Conservar", "keep"), ("Reemplazar", "replace"), ("Cancelar", None)])
def test_github_decision_dialog(window, button, expected):
    chooser = gui.ProjectChooser.__new__(gui.ProjectChooser)
    chooser.root = window.root

    def respond():
        dialog = next(child for child in window.root.winfo_children() if isinstance(child, tk.Toplevel))
        content = dialog.winfo_children()[0]
        checkbox = next(child for child in content.winfo_children() if child.winfo_class() == "TCheckbutton")
        checkbox.invoke()
        buttons = next(child for child in content.winfo_children() if child.winfo_class() == "TFrame")
        next(child for child in buttons.winfo_children() if child.cget("text") == button).invoke()

    window.root.after(10, respond)
    assert chooser._choose_github() == ((expected, True) if expected else None)


def test_github_comparison_and_installation(tmp_path):
    source = tmp_path / "source"
    project = tmp_path / "project"
    (source / "agents").mkdir(parents=True)
    project.mkdir()
    (source / "agents/model.md").write_text("original")
    assert github_status(project, source) == "missing"
    assert prepare_github(project, lambda: pytest.fail("No debe preguntar"), source)
    assert github_status(project, source) == "identical"
    target = project / ".github/agents/model.md"
    before = target.stat().st_mtime_ns
    assert prepare_github(project, lambda: pytest.fail("No debe preguntar"), source)
    assert target.stat().st_mtime_ns == before
    target.write_text("modified")
    assert github_status(project, source) == "different"
    install_github(project, source)
    assert github_status(project, source) == "identical"
    (project / ".github/extra").mkdir()
    assert github_status(project, source) == "different"


def test_github_rejects_external_symlink(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (tmp_path / ".github").symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError, match="enlace"):
        github_status(tmp_path, source)
    with pytest.raises(ValueError, match="enlace"):
        install_github(tmp_path, source)


@pytest.mark.parametrize("decision", ["keep", "replace"])
def test_github_remembers_project_decision(tmp_path, decision):
    source = tmp_path / "source"
    project = tmp_path / "project"
    source.mkdir()
    (source / "agent.md").write_text("analizador")
    (project / ".github").mkdir(parents=True)
    target = project / ".github/agent.md"
    target.write_text("proyecto")
    assert prepare_github(project, lambda: (decision, True), source)
    assert yaml.safe_load((project / "config/github.yml").read_text()) == {"on_difference": decision}
    assert target.read_text() == ("proyecto" if decision == "keep" else "analizador")
    target.write_text("cambio posterior")
    assert prepare_github(project, lambda: pytest.fail("No debe preguntar otra vez"), source)
    assert target.read_text() == ("cambio posterior" if decision == "keep" else "analizador")


def test_github_cancellation_and_one_time_choice(tmp_path):
    source = tmp_path / "source"
    project = tmp_path / "project"
    source.mkdir()
    (source / "agent.md").write_text("analizador")
    (project / ".github").mkdir(parents=True)
    target = project / ".github/agent.md"
    target.write_text("proyecto")
    assert not prepare_github(project, lambda: None, source)
    assert target.read_text() == "proyecto"
    assert prepare_github(project, lambda: ("keep", False), source)
    assert not (project / "config/github.yml").exists()
    assert prepare_github(project, lambda: ("replace", False), source)
    assert target.read_text() == "analizador"
    assert not (project / "config/github.yml").exists()


@pytest.mark.parametrize("restore_fails", [False, True])
def test_github_failed_install_preserves_original(tmp_path, monkeypatch, restore_fails):
    from pathlib import Path
    source = tmp_path / "source"
    source.mkdir()
    (source / "agent.md").write_text("analizador")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/agent.md").write_text("proyecto")
    rename = Path.rename

    def fail_install(path, destination):
        if path.name == "new" or (restore_fails and path.name == "previous"):
            raise OSError("fallo simulado")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_install)
    with pytest.raises(OSError, match="copia original conservada" if restore_fails else "fallo simulado"):
        install_github(tmp_path, source)
    if restore_fails:
        backup, = tmp_path.glob(".github-setup-*/previous/agent.md")
        assert backup.read_text() == "proyecto"
    else:
        assert (tmp_path / ".github/agent.md").read_text() == "proyecto"
        assert not list(tmp_path.glob(".github-setup-*"))


def test_scenario_controls_and_automatic_scope(window):
    assert window.java_frontend.get() == "heuristic"
    assert window.java_frontend.cget("values") == ("heuristic", "javac")
    assert str(window.progress.cget("mode")) == "determinate"
    assert window.har_frame.winfo_manager() == "grid"
    assert window.dyn_frame.winfo_manager() == "grid"
    assert not window.endpoint_frame.winfo_manager()
    window.mode.set("Sólo Dynatrace")
    window._update_scenario()
    assert not window.har_frame.winfo_manager()
    assert window.dyn_frame.winfo_manager() == "grid"
    assert not window.service_frame.winfo_manager()
    assert window.auto_scope.winfo_manager() == "grid"
    window.mode.set("Sólo endpoint + código")
    window._update_scenario()
    assert window.endpoint_frame.winfo_manager() == "grid"
    assert not window.har_frame.winfo_manager()
    assert not window.dyn_frame.winfo_manager()
    assert window.service_frame.winfo_manager() == "grid"
    assert not window.auto_scope.winfo_manager()
    window.environment.set("uat")
    window._update_privacy_note()
    assert window.privacy_note.winfo_manager() == "grid"
    window.environment.set("prd")
    window._update_privacy_note()
    assert not window.privacy_note.winfo_manager()


def test_endpoint_scope_error_does_not_suggest_hidden_option(window, monkeypatch):
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, message: errors.append(message))
    window.mode.current(2)
    window._update_scenario()
    window._run()
    assert "microservicio" in errors[0]
    assert "telemetría" not in errors[0]


def test_repository_tab_reads_yaml_for_each_environment(window, tmp_path):
    tree = window.repository_tree
    item, = tree.get_children()
    assert tree.item(item, "text") == "Service"
    env, = tree.get_children(item)
    assert tree.item(env, "text") == "uat"
    assert tree.item(env, "values")[2] == str(tmp_path)
    config = tmp_path / "config-uat"
    config.mkdir()
    raw = yaml.safe_load(window.catalog_path.read_text())
    raw["configuration_repositories"] = [
        {"repository_id": "cfg", "environment": "uat", "repository_path": str(config)}
    ]
    raw["services"][0]["environments"]["uat"]["configuration_repository_id"] = "cfg"
    raw["services"][0]["java_version"] = 21
    raw["services"][0]["description"] = "Servicio de ejemplo"
    window.catalog_path.write_text(yaml.safe_dump(raw))
    window._refresh_catalog()
    item, = tree.get_children()
    assert tree.item(item, "values")[0] == "21"
    env, = tree.get_children(item)
    assert tree.item(env, "values")[3] == str(config)
    assert not hasattr(window, "_confirm_update_all")


def test_indices_tab_lists_and_opens_selected_index(window, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(gui, "_open_path", opened.append)
    window._render_index_entries([{
        "service_id": "service", "source_fingerprint": "a" * 64, "project_name": "project",
        "status": "REGISTERED", "directory": tmp_path,
    }])
    window.index_tree.selection_set("index-0")
    window._open_selected_index()
    assert opened == [tmp_path]
    assert window.index_tree.item("index-0", "values")[0] == "service"


def test_environment_is_not_selected_implicitly(window, tmp_path, monkeypatch):
    catalog = MicroserviceCatalog(services=[MicroserviceConfig(
        service_id="service", display_name="Service", repository_path=tmp_path,
        environments={"uat": EnvironmentConfig()},
    )])
    window.catalog = catalog
    window.environment.set("")
    window._refresh_environments()
    assert window.environment.get() == ""
    assert window.environment.cget("values") == ("uat",)


def test_case_folder_opens_only_after_graph_finishes(window, tmp_path):
    window.open_button.configure(state="disabled")
    window._graph_started(tmp_path)
    assert window.open_button.instate(["disabled"])
    window._finished("case-1", tmp_path, None, {"graph_status": "READY"})
    assert window.open_button.instate(["!disabled"])


def test_theme_switch_keeps_the_draft_and_navigation(window):
    assert window.root.style.theme_use() == "darkly"
    window.endpoint.insert(0, "/api/keep")
    window.note.insert("1.0", "Revisar recepción")
    dark = window.rail.cget("bg")
    for expected in ("flatly", "darkly"):
        window.theme_button.invoke()
        window.root.update()
        assert window.root.style.theme_use() == expected
        assert (window.rail.cget("bg") == dark) == (expected == "darkly")
        assert window.step == 1 and window.endpoint.get() == "/api/keep"
        assert window.note.get("1.0", "end").strip() == "Revisar recepción"


def test_window_resize_scales_workflow_and_restores_small_layout(window):
    def dimensions(geometry):
        window.root.geometry(geometry)
        window.root.update()
        assert len(window.markers) == 5
        assert all(label.winfo_width() >= label.winfo_reqwidth() - 2 for _, label in window.markers)
        assert len({label.winfo_reqheight() for _, label in window.markers}) == 1
        return abs(window.step_font.cget("size")), window.markers[0][0].winfo_height()

    small = dimensions("1010x695")
    large = dimensions("1650x950")
    assert large[0] > small[0] >= 16
    assert large[1] > small[1] >= 8
    assert dimensions("1010x695") == small
    assert window.step == 1


def test_progress_callback_updates_percentage_and_stage(window):
    window._update_progress({"phase": "graph", "fraction": 0.375, "message": "Consultando servicio"})
    assert int(float(window.progress.cget("value"))) == 38
    assert "Consultando servicio" in window.status.cget("text")
    assert "38%" in window.status.cget("text")


@pytest.mark.parametrize("with_har", [False, True])
@pytest.mark.parametrize("graph_status", ["READY", "FAILED"])
def test_gui_runs_automatic_pipeline(window, tmp_path, monkeypatch, with_har, graph_status):
    errors = []
    warnings = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, message: errors.append(message))
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda title, message, **kwargs: warnings.append(message))
    trace = tmp_path / "trace.csv"
    trace.write_text("content.traceId,content.message\n", encoding="utf-8")
    har = tmp_path / "trace.har"
    har.write_text("{}", encoding="utf-8")
    case_dir = tmp_path / "case-1"
    case_dir.mkdir()
    (case_dir / "context.md").write_text("# Caso\n", encoding="utf-8")
    (case_dir / "evidence.toon").write_text("original", encoding="utf-8")
    manifest = CaseManifest(case_id="case-1", mode=CaseMode.DYNATRACE_ONLY,
                            created_at=datetime.now(timezone.utc), artifacts={"context": "context.md", "evidence": "evidence.toon"})
    requests = []
    frontends = []

    def run_case(request, **kwargs):
        assert kwargs["work_root"] == tmp_path / "project/cases"
        assert kwargs["prepare_v2"] is True
        requests.append(request)
        frontends.append(kwargs["java_frontend"])
        kwargs["on_progress"]({"phase": "graph", "fraction": 0.72, "message": "Consultando símbolos"})
        kwargs["on_graph_start"](case_dir)
        manifest.summary.update(graph_status=graph_status, graph_message="Estado del grafo")
        if graph_status == "READY":
            manifest.artifacts["graph_context"] = "graph-context.toon"
        (case_dir / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
        return manifest, case_dir

    monkeypatch.setattr(gui, "run_case", run_case)
    monkeypatch.setattr(window.root, "after", lambda delay, callback: callback())
    monkeypatch.setattr(gui.threading, "Thread", lambda target, daemon: type("Immediate", (), {"start": lambda self: target()})())
    window.mode.current(0 if with_har else 1)
    window._update_scenario()
    window.dynatrace_paths = [trace]
    window.har_path = har if with_har else None
    window.environment.set("uat")
    window.java_frontend.set("javac")
    window._run()
    saved = json.loads((case_dir / "manifest.json").read_text(encoding="utf-8"))
    assert not errors
    assert requests[0].service_ids == []
    assert requests[0].mode is (CaseMode.HAR_AND_DYNATRACE if with_har else CaseMode.DYNATRACE_ONLY)
    assert requests[0].har_path == (har if with_har else None)
    assert frontends == ["javac"]
    assert saved["summary"]["graph_status"] == graph_status
    assert ("graph_context" in saved["artifacts"]) == (graph_status == "READY")
    assert bool(warnings) == (graph_status == "FAILED")
    assert "Estado del grafo" in window.status.cget("text")
    assert int(float(window.progress.cget("value"))) == 100
    assert window.progress.winfo_manager() == "grid"
    assert (case_dir / "evidence.toon").read_text(encoding="utf-8") == "original"


def test_gui_warns_about_unresolved_components(window, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda title, message, **kwargs: warnings.append(message))
    window._finished("case-1", tmp_path, None, {"unresolved_components": 2, "unresolved_component_names": "edge, search", "graph_status": "SKIPPED"})
    assert "2" in warnings[0] and "edge, search" in warnings[0] and "externos" in warnings[0]


def test_gui_shows_missing_entrypoints_and_sql_as_information(window, tmp_path, monkeypatch):
    notices = []
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda title, message, **kwargs: notices.append((title, message)))
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda *args, **kwargs: pytest.fail("No es un fallo del índice"))
    window._finished("case-1", tmp_path, None, {
        "graph_status": "PARTIAL", "graph_severity": "INFO",
        "graph_message": "Servicio sin punto de entrada HTTP/Feign; revisar mensajería.",
        "sql_structures_unparsed": 7,
    })
    assert "observaciones" in notices[0][0]
    assert "mensajería" in notices[0][1]
    assert "7 consulta(s)" in notices[0][1]


@pytest.mark.skipif(os.environ.get("RUN_CGR_INTEGRATION") != "1", reason="Prueba explícita de cgr aislado")
def test_gui_runs_actual_isolated_graph(window, tmp_path, monkeypatch, caplog):
    repository = tmp_path / "service"
    source = repository / "src" / "main" / "java" / "demo" / "Controller.java"
    source.parent.mkdir(parents=True)
    source.write_text(
        'package demo; @RestController @RequestMapping("/api") class Controller {\n'
        '@PostMapping("/tasks") public void submit(){ persist(); }\n'
        '@PostMapping("/other") public void other(){ persist(); }\n'
        'private void persist(){} }',
        encoding="utf-8",
    )
    trace = tmp_path / "trace.csv"
    trace.write_text(
        'content.traceId,content.message,content.logger.name,componente\n'
        '"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","POST \'/api/tasks\', parameters={}","DispatcherServlet","service"\n',
        encoding="utf-8",
    )
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(yaml.safe_dump({"services": [{
        "service_id": "service", "display_name": "Service", "repository_path": str(repository),
        "source_roots": ["src/main/java"], "environments": {"uat": {"profiles": ["uat"]}},
    }]}), encoding="utf-8")
    shared = window.project / "context/project.md"
    shared.parent.mkdir(parents=True)
    shared.write_text("Contexto del proyecto A", encoding="utf-8")
    window.catalog_path.write_bytes(catalog.read_bytes())
    window._refresh_catalog()
    monkeypatch.setenv("CGR_WORK_ROOT", str(tmp_path / "graph"))
    # Tk dispatches callbacks on the main thread, including progress from the CGR reader.
    from collections import deque

    callbacks = deque()
    monkeypatch.setattr(window.root, "after", lambda delay, callback: callbacks.append(callback))

    def run_and_dispatch():
        window._run()
        while callbacks:
            callbacks.popleft()()

    monkeypatch.setattr(gui, "threading", SimpleNamespace(
        Thread=lambda target, daemon: type("Immediate", (), {"start": lambda self: target()})(),
    ))
    warnings = []
    errors = []
    monkeypatch.setattr(gui.messagebox, "showwarning", lambda title, message, **kwargs: warnings.append(message))
    monkeypatch.setattr(gui.messagebox, "showerror", lambda title, message: errors.append(message))
    window.mode.current(1)
    window._update_scenario()
    window.dynatrace_paths = [trace]
    window.environment.set("uat")
    caplog.set_level("DEBUG", logger="as_is_analyzer")
    run_and_dispatch()
    assert not errors
    assert not warnings
    manifest = json.loads((window.last_case_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["summary"]["dynatrace_records"] == 1
    snapshot = window.last_case_dir / manifest["artifacts"]["project_context"]
    assert snapshot.read_text(encoding="utf-8") == "Contexto del proyecto A"
    shared.write_text("Otra ejecución", encoding="utf-8")
    assert snapshot.read_text(encoding="utf-8") == "Contexto del proyecto A"
    assert manifest["service_ids"] == ["service"]
    assert (window.last_case_dir / gui.MODEL).is_file()
    assert manifest["summary"]["graph_status"] == "READY"
    assert (window.last_case_dir / manifest["artifacts"]["graph_context"]).is_file()
    assert "indexando service" in caplog.text
    assert "símbolo=1/1" in caplog.text
    from as_is_analyzer.toon.codec import decode_toon

    first_context = decode_toon((window.last_case_dir / manifest["artifacts"]["graph_context"]).read_text(encoding="utf-8"))
    assert first_context["projects"][0]["index_status"] == "BUILT"
    trace.write_text(
        'content.traceId,content.message,content.logger.name,componente\n'
        '"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","POST \'/api/other\', parameters={}","DispatcherServlet","service"\n',
        encoding="utf-8",
    )
    run_and_dispatch()
    assert not errors
    assert not warnings
    second_manifest = json.loads((window.last_case_dir / "manifest.json").read_text(encoding="utf-8"))
    second_context = decode_toon((window.last_case_dir / second_manifest["artifacts"]["graph_context"]).read_text(encoding="utf-8"))
    assert second_context["projects"][0]["index_status"] == "REUSED"
    assert first_context["query_depth"] == second_context["query_depth"] == 4
    assert first_context["projects"][0]["queries"][0]["method_name"] == "submit"
    assert second_context["projects"][0]["queries"][0]["method_name"] == "other"
    assert "índice de service reutilizado" in caplog.text
    source.write_text(source.read_text(encoding="utf-8").replace("private void persist(){}", "private void persist(){ int count=1; }"), encoding="utf-8")
    run_and_dispatch()
    assert not errors
    assert not warnings
    third_manifest = json.loads((window.last_case_dir / "manifest.json").read_text(encoding="utf-8"))
    third_context = decode_toon((window.last_case_dir / third_manifest["artifacts"]["graph_context"]).read_text(encoding="utf-8"))
    assert third_context["projects"][0]["index_status"] == "BUILT"
    assert third_context["projects"][0]["index_cache_key"] != second_context["projects"][0]["index_cache_key"]
def test_changed_catalog_blocks_analysis_until_reloaded(window, tmp_path, monkeypatch):
    window.mode.current(1)
    window._update_scenario()
    window.environment.set("uat")
    trace = tmp_path / "trace.csv"
    trace.write_text("message\nexample", encoding="utf-8")
    window.dynatrace_paths = [trace]
    window.catalog_path.write_text("services: []")
    monkeypatch.setattr(gui, "run_case", lambda *a, **kw: pytest.fail("No valid catalog"))
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: errors.append(a))
    window._run()
    assert errors and not window.work_root.exists()


def test_linear_candidates_are_not_an_implicit_fallback(window, tmp_path, monkeypatch):
    (tmp_path / "candidate.toon").write_text("schema_version: 1", encoding="utf8")
    window.review_case.set(str(tmp_path))
    with pytest.raises(ValueError, match="modeling"):
        window._review_candidate_path()


def test_window_prepares_v2_and_only_humans_release_it(window, tmp_path, monkeypatch):
    from as_is_analyzer.review.workspace import prepare_case
    from as_is_analyzer.review.modeling import validate_case
    from as_is_analyzer.review.refinement import read
    from as_is_analyzer.review.approval_v2 import record_paths

    folder = window.work_root / "case-100"
    folder.mkdir(parents=True)
    for name in ("evidence.toon", "context.md", "correlation-report.json"):
        (folder / name).write_text("demo")
    manifest = CaseManifest(case_id=folder.name, mode=CaseMode.ENDPOINT_ONLY, environment="uat",
                            created_at=datetime.now(timezone.utc), artifacts={"evidence":"evidence.toon"})
    prepare_case(folder, SimpleNamespace(mode=CaseMode.ENDPOINT_ONLY, endpoint="/api/demo", http_method="POST"),
                 {"route_matches":[]}, manifest)
    window.review_case.set(str(folder))
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: errors.append(str(a)))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    window._copy_case_prompt()
    prompt = window.root.clipboard_get()
    assert str(folder) in prompt and "aprobación humana" in prompt and gui.HANDOFF in prompt
    assert "snapshot" in prompt and "findings" in prompt and "candidate.toon en DRAFT" not in prompt
    draft = read(folder / gui.HANDOFF)
    graph, _ = validate_case(folder)
    assert graph.schema_version == 2 and not (folder / "candidate.toon").exists()
    node = next(n for n in graph.nodes if n.type == "serviceTask")
    suggestion = dict(snapshot=draft["snapshot"], analyst="Fuentes del caso", modeler="Alcance provisional",
                      reviewer="Aclarar el componente", findings=[dict(evidence_id=node.evidence_ids[0],
                      node_id=node.id, label="Comprobar ruta de prueba", note="Falta localizar el controlador.", pending=True)])
    from as_is_analyzer.review.workspace import proposal_summary
    assert suggestion["findings"][0]["label"] in proposal_summary(folder, json.dumps(suggestion))
    from as_is_analyzer.gui_proposal import ProposalDialog
    window._import_feedback()
    dialog = next(c for c in window.root.winfo_children() if isinstance(c, ProposalDialog))
    dialog.raw.insert("1.0", json.dumps(suggestion))
    dialog.load()
    window.root.update()
    assert dialog.forward.instate(["disabled"])
    dialog.tree.selection_set("label:0")
    dialog.choose("Aceptar")
    assert dialog.forward.instate(["!disabled"])
    selection, _, report = dialog.review.preview()
    assert not selection.findings[0].note and "Comprobar ruta de prueba" in report
    assert suggestion["findings"][0]["note"] not in report
    assert not (folder / "refinements/copilot.json").exists()
    dialog.destroy()
    assert not (folder / "refinements/history").exists()
    window._apply_feedback(folder, json.dumps(suggestion))
    saved = ProposalDialog(window, folder, gui.PROJECT_ROOT / "templates/camunda7")
    saved.load_saved()
    window.root.update()
    for key, item in saved.review.items.items():
        saved.tree.selection_set(key)
        window.root.update()
        assert item.unchanged
        assert saved.detail.get("1.0", "end").count(item.text) == 1
    assert saved.forward.instate(["disabled"])
    saved.destroy()
    changed = dict(suggestion, reviewer="Nueva observación de la revisión")
    changed["findings"] = [dict(suggestion["findings"][0], pending=False)]
    dialog = ProposalDialog(window, folder, gui.PROJECT_ROOT / "templates/camunda7")
    dialog.raw.insert("1.0", json.dumps(changed))
    dialog.load()
    window.root.update()
    dialog.tree.selection_set("reviewer")
    window.root.update()
    assert dialog.side_by_side.winfo_manager()
    assert [box.get("1.0", "end").strip() for box in dialog.compare_panels] == [suggestion["reviewer"], changed["reviewer"]]
    dialog.tree.selection_set("note:0")
    window.root.update()
    assert "Pendiente → Nota" in dialog.detail.get("1.0", "end")
    assert not dialog.review.items["note:0"].unchanged
    assert not dialog.side_by_side.winfo_manager()
    dialog.destroy()
    assert window.step == 3 and len(list((folder / "refinements/history").glob("*/review.md"))) == 1
    launched = []
    monkeypatch.setattr(gui.shutil, "which", lambda name: "/usr/bin/code")
    monkeypatch.setattr(gui.subprocess, "Popen", lambda argv: launched.append(argv))
    window._preview()
    assert not errors
    preview = folder / "preview/borrador-v1.bpmn"
    assert "BORRADOR" in preview.read_text() and 'isExecutable="true"' not in preview.read_text()
    assert launched == [["/usr/bin/code", "--reuse-window", str(preview)]]
    window._list_cases()
    assert window.step == "cases"
    window.cases.selection_set(str(folder))
    window._resume_selected()
    assert window.step == 3 and window._case_path() == folder
    assert any(n.name == "Comprobar ruta de prueba" for n in validate_case(folder)[0].nodes)
    window.tabs.select(2)
    window.root.update()
    assert not errors
    review, approval = record_paths(folder / gui.MODEL)
    assert not review.exists() and not approval.exists()
    window._generate_review_bpmn()
    assert errors.pop() and not (folder / "bpmn").exists()
    window._decision()
    assert window.step == 4 and not review.exists() and not approval.exists()
    window._resume(folder)
    assert window.step == 4 and not window.accept_partial.get()
    window._back()
    assert window.step == 3 and not review.exists()
    window._decision()
    assert not errors
    window.review_approver.set("Persona revisora")
    window._approve_review_model()
    assert "parcial" in errors.pop() and not approval.exists()
    window.accept_partial.set(True)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: False)
    window._approve_review_model()
    assert not review.exists() and not approval.exists()
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    window._approve_review_model()
    assert window.step == 5 and not errors and approval.exists()
    assert not window.preview_button.winfo_manager()
    assert not (folder / "refinements/decision.pending").exists()
    (folder / "context.md").write_text("modificado", encoding="utf8")
    window._generate_review_bpmn()
    assert errors and not (folder / "bpmn").exists()


def test_agent_review_requires_human_consent_and_generates_locally(window, tmp_path, monkeypatch):
    from as_is_analyzer.evidence_store import build_index
    from as_is_analyzer.review.refinement import initialize
    from as_is_analyzer.review.modeling import model_case
    from as_is_analyzer.review.approval_v2 import record_paths

    folder = tmp_path / "external-case"
    index = tmp_path / "evidence.sqlite"
    steps = [{"service": "orders", "source": "Sample.java", "line": n, "order": n, "kind": kind}
             for n, kind in enumerate(("entry", "method", "jpa", "publish"), 1)]
    build_index({"transfer_flow": {"entry": "/api/test", "steps": steps,
                                   "async_links": [{"delivery": "POSSIBLE", "consumer": "users"}]}}, index)
    initialize(folder, index, None, "sample")
    model_case(folder)
    window.review_case.set(str(folder))
    errors = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: errors.append(str(a)))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    window._agent_review()
    window._decision()
    assert not errors
    assert (folder / gui.REPORT).is_file()
    submitted, approved = record_paths(folder / gui.MODEL)
    assert window.step == 4 and not submitted.exists() and not approved.exists()
    window.review_approver.set("Revisor de prueba")
    window._approve_review_model()
    assert errors and "parcial" in errors.pop()
    assert not approved.exists()
    window.accept_partial.set(True)
    window._approve_review_model()
    assert not errors and approved.is_file()
    assert window.step == 5 and window.generate_button.winfo_manager() == "pack"
    window._generate_review_bpmn()
    assert not errors and list((folder / "bpmn").glob("*.bpmn"))
    assert b"BORRADOR" not in (folder / "bpmn/v1.bpmn").read_bytes()
    assert not window.generate_button.winfo_manager()
    assert window.code_button.winfo_manager() == "pack"
    window._resume(folder)
    assert window.step == 5
    window._settings()
    assert window.step == "settings"
    window._new_analysis()
    assert window.step == 1 and not window.review_case.get()
    assert not (window.project / "knowledge/flows").exists()


def test_project_chooser_keeps_analysis_closed_until_catalog_is_valid(window, tmp_path, monkeypatch):
    from as_is_analyzer.project_setup import prepare_catalog
    from as_is_analyzer.locations import project_catalog

    folder = tmp_path / "another project"
    folder.mkdir()
    monkeypatch.setenv("CGR_WORK_ROOT", str(tmp_path / "previous/indices"))
    chooser = gui.ProjectChooser(window.root)
    chooser.path.set(str(folder))
    opened = []
    errors = []
    monkeypatch.setattr(gui, "AnalyzerWindow", lambda root: opened.append(gui.catalog_file()))
    monkeypatch.setattr(gui.messagebox, "showerror", lambda *a, **kw: errors.append(a))
    chooser.start()
    assert errors and not opened
    assert not (folder / "cases").exists()
    catalog = prepare_catalog(folder)
    catalog.write_text(window.catalog_path.read_text(encoding="utf-8"), encoding="utf-8")
    chooser.start()
    assert opened == [project_catalog(folder)]
    assert (folder / "cases").is_dir()
    assert gui.graph_root() == folder / "indices"
