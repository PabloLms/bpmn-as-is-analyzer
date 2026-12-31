from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from as_is_analyzer.cgr_paths import graph_root, graph_workspace


LOG = logging.getLogger(__name__)
PROGRESS_PREFIX = "AS_IS_CGR_EVENT "
SAFE_SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")


@dataclass(frozen=True)
class GraphResult:
    status: str
    message: str
    severity: str | None = None


@dataclass(frozen=True)
class GraphProcessResult:
    returncode: int
    phase: str
    error_type: str | None = None


def _log_progress(
    line: str,
    service_ids: set[str],
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> str | None:
    if not line.startswith(PROGRESS_PREFIX) or len(line) > 4096:
        return None
    try:
        data = json.loads(line[len(PROGRESS_PREFIX):])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    event = data.get("event")
    if not isinstance(event, str):
        return None
    service = data.get("service_id")
    service = service if isinstance(service, str) and service in service_ids and SAFE_SERVICE.fullmatch(service) else "[omitido]"
    index = data.get("index") if type(data.get("index")) is int and 0 <= data["index"] <= 1_000_000 else 0
    total = data.get("total") if type(data.get("total")) is int and 0 <= data["total"] <= 1_000_000 else 0
    elapsed = data.get("elapsed")
    elapsed = elapsed if type(elapsed) in {int, float} and 0 <= elapsed <= 1_000_000 else 0
    if on_progress:
        progress = {"event": event, "service_id": service}
        for field in ("index", "total", "service_index", "service_total", "callees"):
            value = data.get(field)
            if type(value) is int and 0 <= value <= 1_000_000:
                progress[field] = value
        for field in ("status", "reason", "callees_status"):
            value = data.get(field)
            if isinstance(value, str) and len(value) <= 80:
                progress[field] = value
        try:
            on_progress(progress)
        except Exception as error:
            LOG.warning("No se pudo actualizar el progreso de CGR: tipo=%s", type(error).__name__)
    if event == "worker_start":
        LOG.info("Worker cgr iniciado: servicios=%d", total)
        return "iniciando worker"
    if event == "cache_check":
        LOG.info("cgr [%d/%d]: comprobando índice de %s", index, total, service)
        return f"comprobando índice de {service}"
    if event == "cache_ready":
        status = data.get("status")
        LOG.info("cgr [%d/%d]: índice de %s %s", index, total, service, "reutilizado" if status == "REUSED" else "creado")
        return f"índice disponible de {service}"
    if event == "cache_failed":
        reason = data.get("reason")
        LOG.error("cgr: índice no disponible para %s, motivo=%s", service, "SOURCE_CHANGED" if reason == "SOURCE_CHANGED" else "INDEX_FAILED")
        return f"índice no disponible de {service}"
    if event == "replica_start":
        LOG.info("cgr [%d/%d]: preparando réplica de %s", index, total, service)
        return f"preparando réplica de {service}"
    if event == "replica_done":
        LOG.info("cgr [%d/%d]: réplica de %s preparada, duración=%.2fs", index, total, service, elapsed)
        return f"réplica preparada de {service}"
    if event == "replica_failed":
        reason = data.get("reason")
        if reason == "CATALOG_NOT_FOUND":
            LOG.error("cgr: servicio %s ya no está en el catálogo", service)
        else:
            LOG.error("cgr: no se pudo copiar %s; revisa permisos y longitud de ruta", service)
        return f"réplica fallida de {service}"
    if event == "index_start":
        LOG.info("cgr [%d/%d]: indexando %s", index, total, service)
        return f"indexando {service}"
    if event == "index_done":
        exit_code = data.get("exit_code") if type(data.get("exit_code")) is int else -1
        if exit_code:
            LOG.error("cgr: indexación fallida para %s, código=%d, duración=%.2fs", service, exit_code, elapsed)
            return f"indexación fallida para {service}"
        else:
            LOG.info("cgr: indexación terminada para %s, duración=%.2fs", service, elapsed)
        return f"indexación terminada para {service}"
    if event == "symbols_start":
        LOG.info("cgr: %s tiene %d símbolos por resolver", service, total)
        return f"resolviendo símbolos de {service}"
    if event in {"symbol_start", "symbol_done"}:
        raw_status = data.get("status")
        status = raw_status if isinstance(raw_status, str) and raw_status in {"RESOLVED_UNIQUE", "AMBIGUOUS", "NOT_FOUND", "FAILED", "INVALID_OUTPUT"} else "UNKNOWN"
        callees = data.get("callees") if type(data.get("callees")) is int else 0
        raw_callees_status = data.get("callees_status")
        callees_status = raw_callees_status if isinstance(raw_callees_status, str) and raw_callees_status in {"PARSED", "INVALID_OR_FAILED", "NOT_REQUESTED"} else "UNKNOWN"
        LOG.debug("cgr: servicio=%s, símbolo=%d/%d, etapa=%s, resolución=%s, llamadas=%d, estado_llamadas=%s", service, index, total, event, status, callees, callees_status)
        if event == "symbol_done" and (status in {"FAILED", "INVALID_OUTPUT"} or callees_status == "INVALID_OR_FAILED"):
            LOG.warning("cgr: consulta incompleta para servicio=%s, símbolo=%d/%d", service, index, total)
        return f"resolviendo símbolo {index}/{total} de {service}"
    if event == "service_done":
        LOG.info("cgr [%d/%d]: servicio %s terminado, duración=%.2fs", index, total, service, elapsed)
        return f"servicio {service} terminado"
    if event == "report_ready":
        LOG.info("cgr: reporte preparado para %d servicios", total)
        return "reporte preparado"
    if event == "worker_error":
        error_type = data.get("error_type")
        if not isinstance(error_type, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", error_type):
            error_type = "Error"
        LOG.error("cgr: el worker finalizó con error de tipo %s; consulta el estado del caso", error_type)
        return "error del worker"
    return None


def _run_graph_process(
    command: list[str],
    project_root: Path,
    environment: dict[str, str],
    timeout: float,
    service_ids: list[str],
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> GraphProcessResult:
    started = time.monotonic()
    state = {"phase": "iniciando worker", "error_type": None, "failure_phase": None}
    process = subprocess.Popen(
        command, cwd=project_root, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )

    def consume_output() -> None:
        if process.stdout is not None:
            for line in process.stdout:
                phase = _log_progress(line, set(service_ids), on_progress)
                if phase:
                    if phase == "error del worker":
                        LOG.error("cgr falló durante la etapa: %s", state["phase"])
                        state["failure_phase"] = state["phase"]
                        try:
                            error_type = json.loads(line[len(PROGRESS_PREFIX):]).get("error_type")
                        except (ValueError, TypeError, AttributeError):
                            error_type = None
                        if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", error_type):
                            state["error_type"] = error_type
                    state["phase"] = phase

    reader = threading.Thread(target=consume_output, name="cgr-log-reader", daemon=True)
    reader.start()
    try:
        while True:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                LOG.error("cgr agotó el tiempo de espera: etapa=%s, límite=%.0fs", state["phase"], timeout)
                process.kill()
                process.wait()
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                returncode = process.wait(timeout=min(15, remaining))
                break
            except subprocess.TimeoutExpired:
                LOG.info("cgr sigue activo: etapa=%s, transcurrido=%.0fs", state["phase"], time.monotonic() - started)
    finally:
        reader.join(timeout=2)
    if returncode:
        LOG.error("cgr terminó durante la etapa %s con código=%d", state["phase"], returncode)
    return GraphProcessResult(returncode, state["failure_phase"] or state["phase"], state["error_type"])


# Desktop launchers may omit VS Code's bundled tools from PATH.
_LINUX_CODE_ROOTS = (
    Path("/usr/share/code"),
    Path("/usr/share/code-insiders"),
    Path("/snap/code/current/usr/share/code"),
    Path("/usr/share/codium"),
)


def _ripgrep_directory() -> Path | None:
    executable = shutil.which("rg")
    if executable:
        return Path(executable).parent
    if platform.system() == "Linux":
        arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
        if arch:
            for install in _LINUX_CODE_ROOTS:
                modules = install / "resources/app/node_modules.asar.unpacked/@vscode"
                for directory in (modules / "ripgrep-universal/bin" / f"linux-{arch}", modules / "ripgrep/bin"):
                    if shutil.which("rg", path=str(directory)):
                        return directory
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data) / "Programs" / "Microsoft VS Code"
        matches = sorted(base.glob("*/resources/app/node_modules.asar.unpacked/@vscode/ripgrep-universal/bin/win32-x64/rg.exe"))
        if matches:
            return matches[-1].parent
    return None


def enrich_case_with_graph(
    case_dir: Path,
    service_ids: list[str],
    catalog_path: Path,
    project_root: Path,
    java_frontend: str = "heuristic",
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> GraphResult:
    if not service_ids:
        LOG.info("Grafo omitido: no hay servicios resueltos")
        return GraphResult("SKIPPED", "No hay servicios seleccionados para el grafo.")
    if java_frontend not in {"heuristic", "javac"}:
        raise ValueError("java_frontend must be heuristic or javac")
    case_dir = case_dir.expanduser().resolve()
    catalog_path = catalog_path.expanduser().resolve()
    project_root = project_root.expanduser().resolve()
    python = project_root / ".venv-cgr" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if os.name != "nt" and not python.is_file():
        python = project_root / ".venv-cgr-linux/bin/python"
    script = project_root / "engine" / "src" / "as_is_analyzer" / "cgr_worker.py"
    if not python.is_file() or not script.is_file():
        LOG.error("Code-Graph-RAG no disponible: falta el entorno aislado o el worker")
        return GraphResult("UNAVAILABLE", "Falta el entorno aislado de Code-Graph-RAG; instala requirements-cgr.txt en .venv-cgr.")
    ripgrep = _ripgrep_directory()
    if ripgrep is None:
        LOG.error("Code-Graph-RAG no disponible: no se encontró ripgrep")
        hint = " En Ubuntu, ejecuta sudo apt install ripgrep." if platform.system() == "Linux" else ""
        return GraphResult("UNAVAILABLE", "Code-Graph-RAG requiere ripgrep (rg)." + hint +
                           " Reinicia la GUI y prepara un caso nuevo.")

    manifest = json.loads((case_dir / "manifest.json").read_text(encoding="utf-8"))
    case_id = manifest["case_id"]
    if case_id != case_dir.name:
        return GraphResult("FAILED", "El identificador del caso no coincide con su carpeta.")
    environment = os.environ.copy()
    environment["PATH"] = str(ripgrep) + os.pathsep + environment.get("PATH", "")
    environment["PYTHONUTF8"] = "1"
    work_root = graph_root()
    environment["CGR_WORK_ROOT"] = str(work_root)
    report_path = graph_workspace(work_root, case_id) / "graph-report.json"
    command = [str(python), str(script), "--case-dir", str(case_dir), "--catalog", str(catalog_path)]
    command.extend(["--java-frontend", java_frontend])
    for service_id in service_ids:
        command.extend(["--service", service_id])

    def report_graph_progress(event: dict[str, Any]) -> None:
        service_index = event.get("service_index", event.get("index", 0))
        service_total = event.get("service_total", event.get("total", 0))
        if service_index <= 0 or service_total <= 0:
            return
        event_name = event.get("event")
        local_progress = {
            "cache_check": 0.02,
            "replica_start": 0.05,
            "replica_done": 0.18,
            "index_start": 0.22,
            "index_done": 0.62,
            "cache_ready": 0.62,
            "symbols_start": 0.65,
            "service_done": 1.0,
        }.get(event_name)
        if event_name in {"symbol_start", "symbol_done"}:
            symbol_total = event.get("total", 0)
            symbol_index = event.get("index", 0)
            if symbol_total <= 0:
                return
            completed_symbols = symbol_index - int(event_name == "symbol_start")
            local_progress = 0.65 + 0.3 * completed_symbols / symbol_total
        if local_progress is None:
            return
        progress = ((service_index - 1) + local_progress) / service_total
        service = event.get("service_id", "servicio")
        message = f"CGR [{service_index}/{service_total}]: {service}, {event_name.replace('_', ' ')}"
        if event_name in {"symbol_start", "symbol_done"}:
            message += f" ({event.get('index', 0)}/{event.get('total', 0)} símbolos)"
        if on_progress:
            on_progress({"phase": "graph", "fraction": progress, "message": message})

    try:
        LOG.debug("Iniciando proceso cgr aislado: caso=%s, servicios=%d, límite=1800s", case_id, len(service_ids))
        graph_process = _run_graph_process(
            command, project_root, environment, 1800, service_ids, report_graph_progress
        )
        if graph_process.returncode != 0:
            LOG.error("Proceso cgr finalizó con código=%d", graph_process.returncode)
            error_type = graph_process.error_type or "Error de proceso"
            return GraphResult("FAILED", f"Code-Graph-RAG falló al {graph_process.phase}: {error_type} (código {graph_process.returncode}).")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        LOG.debug("Informe técnico de cgr (sensible): %s", report_path)
        LOG.info("Adjuntando contexto del grafo al caso %s", case_id)
        attach = subprocess.run(
            [str(python), str(script), "--case-dir", str(case_dir), "--attach-report", str(report_path)],
            cwd=project_root, env=environment, capture_output=True, text=True, timeout=120,
        )
        if attach.returncode != 0 or not (case_dir / "graph-context.toon").is_file():
            LOG.error("No se pudo adjuntar el grafo: código=%d", attach.returncode)
            return GraphResult("FAILED", "No se pudo adjuntar el contexto del grafo al caso.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        LOG.error("Code-Graph-RAG falló: tipo=%s", type(error).__name__)
        return GraphResult("FAILED", f"No se pudo completar Code-Graph-RAG ({type(error).__name__}).")
    projects = report.get("projects", [])
    failures = sum(project.get("index_exit_code") != 0 for project in projects)
    empty_projects = sum(not project.get("queries") for project in projects)
    queries = [query for project in projects for query in project.get("queries", [])]
    resolved = sum(query.get("resolution_status") == "RESOLVED_UNIQUE" for query in queries)
    incomplete_callees = sum(
        query.get("resolution_status") == "RESOLVED_UNIQUE"
        and (query.get("callees_exit_code") != 0 or query.get("callees_output_status") != "PARSED")
        for query in queries
    )
    if projects and failures == len(projects):
        LOG.error("No se pudo indexar ningún servicio: fallidos=%d", failures)
        return GraphResult("FAILED", "No se pudo indexar ningún servicio; revisa graph-context.toon y los logs de cada réplica.")
    if len(projects) != len(service_ids) or failures or empty_projects or not queries or resolved != len(queries) or incomplete_callees:
        only_missing_entrypoints = (
            len(projects) == len(service_ids) and not failures and empty_projects > 0
            and bool(queries) and resolved == len(queries) and not incomplete_callees
        )
        if only_missing_entrypoints:
            LOG.info("Grafo consultado: símbolos=%d/%d, servicios sin punto de entrada=%d", resolved, len(queries), empty_projects)
            missing_names = [project.get("service_id") for project in projects if not project.get("queries") and project.get("service_id") in service_ids]
            missing_label = ", ".join(missing_names) if len(missing_names) == empty_projects else f"{empty_projects} servicio(s)"
            return GraphResult(
                "PARTIAL",
                f"Se resolvieron {resolved} de {len(queries)} métodos consultados. "
                f"En {missing_label} no se identificó un método de entrada HTTP/Feign para este caso; "
                "el índice existe, pero los recorridos de mensajería requieren revisión.",
                "INFO",
            )
        LOG.warning("Grafo parcial: proyectos=%d, fallidos=%d, símbolos=%d/%d, consultas incompletas=%d", len(projects), failures, resolved, len(queries), incomplete_callees)
        return GraphResult("PARTIAL", f"Grafo incompleto: {resolved}/{len(queries)} métodos resueltos, {failures} servicios con error, {empty_projects} sin punto de entrada y {incomplete_callees} consultas incompletas. Revisa graph-context.toon.", "WARNING")
    LOG.info("Grafo listo: proyectos=%d, símbolos=%d", len(projects), resolved)
    return GraphResult("READY", f"Grafo estático: {resolved} símbolos resueltos; ejecución y versión desplegada no verificadas.")