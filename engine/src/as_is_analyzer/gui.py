from __future__ import annotations

import os
import getpass
import shutil
import logging
import json
import sys
import subprocess
import threading
import traceback
from pathlib import Path
from tkinter import END, EXTENDED, filedialog, messagebox, ttk
import tkinter as tk
import ttkbootstrap as bootstrap

from .gui_flow import CaseScreens, show_text, DARK_THEME, theme_button
from as_is_analyzer.case_management import CaseMode, CaseRequest
from as_is_analyzer.case_runner import run_case
from as_is_analyzer.cgr_cache import list_registered_indices
from as_is_analyzer.locations import catalog_file, cases_dir
from as_is_analyzer.cgr_paths import graph_root
from as_is_analyzer.microservice_catalog import MicroserviceCatalog
from as_is_analyzer.project_setup import activate_project, prepare_catalog, prepare_github, project_services
from as_is_analyzer.locations import project_dir
from as_is_analyzer.review.agent_case import MODEL, REPORT, paths, report_case, review_case
from as_is_analyzer.review.approval_v2 import approve_v2, check_review, record_paths, verify_v2
from as_is_analyzer.review.modeling import validate_case
from as_is_analyzer.bpmn.generator_v2 import generate_bpmn_v2
from as_is_analyzer.review.workspace import HANDOFF, import_response, agent_prompt, new_revision
PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODE_LABELS = {
    "HAR + Dynatrace": CaseMode.HAR_AND_DYNATRACE,
    "Sólo Dynatrace": CaseMode.DYNATRACE_ONLY,
    "Sólo endpoint + código": CaseMode.ENDPOINT_ONLY,
}
LOG = logging.getLogger(__name__)


def _open_path(path: Path) -> None:
    if os.name == "nt":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def configure_console_logging() -> None:
    logger = logging.getLogger("as_is_analyzer")
    level_name = os.environ.get("AS_IS_LOG_LEVEL", "DEBUG").strip().upper()
    level = logging.getLevelNamesMapping().get(level_name, logging.DEBUG)
    logger.setLevel(level)
    logger.propagate = False
    handler = next((item for item in logger.handlers if getattr(item, "_as_is_console", False)), None)
    if handler is None:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s [%(name)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        setattr(handler, "_as_is_console", True)
        logger.addHandler(handler)
    LOG.info("Consola de diagnóstico activa: nivel=%s", logging.getLevelName(level))


class AnalyzerWindow(CaseScreens):
    def __init__(self, root: tk.Tk):
        self.root = root
        self.project = project_dir()
        self.catalog_path = catalog_file()
        self.work_root = cases_dir()
        self.root.title(f"BPMN AS-IS Analyzer · {self.project.name}")
        self.root.geometry("1220x810")
        self.root.minsize(1010, 695)
        self.har_path: Path | None = None
        self.dynatrace_paths: list[Path] = []
        self.last_case_dir: Path | None = None
        self._service_ids: list[str] = []
        self.catalog = MicroserviceCatalog()
        self._build()
        self._refresh_catalog()

    def _build(self) -> None:
        container = self._build_shell()
        container.columnconfigure(0, weight=1, uniform="columns")
        container.columnconfigure(1, weight=1, uniform="columns")
        container.rowconfigure(0, weight=1)
        inputs = ttk.Frame(container, padding=(0, 0, 18, 0))
        inputs.grid(row=0, column=0, sticky="nsew")
        inputs.columnconfigure(0, weight=1)
        selection = ttk.Frame(container, padding=(18, 0, 0, 0))
        selection.grid(row=0, column=1, sticky="nsew")
        selection.columnconfigure(0, weight=1)

        ttk.Label(inputs, text="Entradas", font=("Segoe UI Semibold", 13)).grid(row=0, column=0, sticky="w", pady=(0, 12))
        scenario = ttk.Frame(inputs)
        scenario.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        scenario.columnconfigure(0, weight=1)
        ttk.Label(scenario, text="Escenario").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.mode = ttk.Combobox(scenario, state="readonly", values=list(MODE_LABELS))
        self.mode.current(0)
        self.mode.grid(row=1, column=0, sticky="ew")
        self.mode.bind("<<ComboboxSelected>>", self._update_scenario)

        self.har_frame = ttk.Frame(inputs)
        self.har_frame.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        self.har_frame.columnconfigure(0, weight=1)
        ttk.Label(self.har_frame, text="Archivo HAR").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.har_display = ttk.Label(self.har_frame, text="Sin seleccionar", anchor="w", wraplength=310)
        self.har_display.grid(row=1, column=0, sticky="ew")
        ttk.Button(self.har_frame, text="Elegir…", command=self._choose_har).grid(row=1, column=1, padx=(8, 0))

        self.dyn_frame = ttk.Frame(inputs)
        self.dyn_frame.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        self.dyn_frame.columnconfigure(0, weight=1)
        ttk.Label(self.dyn_frame, text="Dynatrace CSV / JSON").grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.dyn_list = tk.Listbox(self.dyn_frame, height=4, selectmode=EXTENDED, exportselection=False, relief="solid", borderwidth=1)
        self.dyn_list.grid(row=1, column=0, columnspan=2, sticky="ew")
        dyn_buttons = ttk.Frame(self.dyn_frame)
        dyn_buttons.grid(row=2, column=0, columnspan=2, sticky="w", pady=(7, 0))
        ttk.Button(dyn_buttons, text="Agregar…", command=self._choose_dynatrace).pack(side="left")
        ttk.Button(dyn_buttons, text="Quitar", command=self._remove_dynatrace).pack(side="left", padx=(8, 0))

        self.endpoint_frame = ttk.Frame(inputs)
        self.endpoint_frame.grid(row=4, column=0, sticky="ew", pady=(0, 12))
        self.endpoint_frame.columnconfigure(1, weight=1)
        ttk.Label(self.endpoint_frame, text="Endpoint y método").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 5))
        self.http_method = ttk.Combobox(self.endpoint_frame, state="readonly", values=("GET", "POST", "PUT", "PATCH", "DELETE"), width=8)
        self.http_method.current(0)
        self.http_method.grid(row=1, column=0, padx=(0, 8))
        self.endpoint = ttk.Entry(self.endpoint_frame)
        self.endpoint.grid(row=1, column=1, sticky="ew")

        ttk.Label(selection, text="Alcance", font=("Segoe UI Semibold", 13)).grid(row=0, column=0, sticky="w", pady=(0, 12))
        self.auto_scope = ttk.Label(selection, text="Servicios detectados desde Dynatrace", wraplength=330)
        self.auto_scope.grid(row=1, column=0, sticky="w", pady=(0, 10))
        self.service_frame = ttk.Frame(selection)
        self.service_frame.grid(row=2, column=0, sticky="ew")
        self.service_frame.columnconfigure(0, weight=1)
        service_heading = ttk.Frame(self.service_frame)
        service_heading.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 5))
        ttk.Label(service_heading, text="Microservicios").pack(side="left")
        self.service_count = ttk.Label(service_heading, text="0 seleccionados")
        self.service_count.pack(side="right")
        self.service_list = tk.Listbox(self.service_frame, height=8, selectmode=tk.MULTIPLE, exportselection=False, relief="solid", borderwidth=1)
        self.service_list.grid(row=1, column=0, sticky="ew")
        scrollbar = ttk.Scrollbar(self.service_frame, orient="vertical", command=self.service_list.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.service_list.configure(yscrollcommand=scrollbar.set)
        service_buttons = ttk.Frame(self.service_frame)
        service_buttons.grid(row=2, column=0, columnspan=2, sticky="w", pady=(7, 0))
        ttk.Button(service_buttons, text="Abrir YAML…", command=self._open_catalog).pack(side="left")
        ttk.Button(service_buttons, text="Recargar YAML", command=self._refresh_catalog).pack(side="left", padx=(8, 0))

        ttk.Label(selection, text="Entorno").grid(row=3, column=0, sticky="w", pady=(14, 5))
        self.environment = ttk.Combobox(selection, state="readonly", values=())
        self.environment.grid(row=4, column=0, sticky="ew")
        self.environment.bind("<<ComboboxSelected>>", self._update_privacy_note)
        ttk.Label(selection, text="Análisis Java").grid(row=5, column=0, sticky="w", pady=(12, 5))
        self.java_frontend = ttk.Combobox(selection, state="readonly", values=("heuristic", "javac"))
        self.java_frontend.set("heuristic")
        self.java_frontend.grid(row=6, column=0, sticky="ew")
        self.privacy_note = ttk.Label(selection, text="DEV/UAT: usa solo entradas autorizadas. Los archivos del caso son sensibles.", bootstyle="warning", wraplength=350)
        self.privacy_note.grid(row=7, column=0, sticky="w", pady=(6, 0))
        self.privacy_note.grid_remove()
        self.service_list.bind("<<ListboxSelect>>", self._refresh_environments)
        ttk.Separator(container).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 10))
        actions = ttk.Frame(container)
        actions.grid(row=4, column=0, columnspan=2, sticky="ew")
        self.run_button = ttk.Button(actions, text="Preparar caso", command=self._run, bootstyle="primary")
        self.run_button.pack(side="left")
        self.input_status = ttk.Label(actions, text="El análisis se ejecutará en este equipo.")
        self.input_status.pack(side="left", padx=12)
        self._update_scenario()

    def _update_scenario(self, _event=None) -> None:
        mode = MODE_LABELS[self.mode.get()]
        for frame, visible in (
            (self.har_frame, mode is CaseMode.HAR_AND_DYNATRACE),
            (self.dyn_frame, mode is not CaseMode.ENDPOINT_ONLY),
            (self.endpoint_frame, mode is CaseMode.ENDPOINT_ONLY),
            (self.auto_scope, mode is not CaseMode.ENDPOINT_ONLY),
            (self.service_frame, mode is CaseMode.ENDPOINT_ONLY),
        ):
            frame.grid() if visible else frame.grid_remove()
        if self._service_ids:
            self._refresh_environments()

    def _update_privacy_note(self, _event=None) -> None:
        if self.environment.get().casefold() in {"dev", "uat"}:
            self.privacy_note.grid()
        else:
            self.privacy_note.grid_remove()

    def _build_repositories_tab(self, notebook: ttk.Notebook) -> None:
        frame = ttk.Frame(notebook, padding=16)
        notebook.add(frame, text="Repositorios")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        actions = ttk.Frame(frame)
        actions.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Button(actions, text="Abrir YAML…", command=self._open_catalog).pack(side="left")
        ttk.Button(actions, text="Recargar YAML", command=self._refresh_catalog).pack(side="left", padx=8)
        ttk.Label(actions, text=str(self.catalog_path), wraplength=315).pack(side="left")
        self.repository_tree = ttk.Treeview(frame, columns=("java", "profiles", "path", "config"), show="tree headings")
        for key, label, width in (("#0", "Servicio / entorno", 190), ("java", "Java", 60),
                                  ("profiles", "Perfiles", 120), ("path", "Ruta local", 310),
                                  ("config", "Configuración", 290)):
            self.repository_tree.heading(key, text=label)
            self.repository_tree.column(key, width=width, minwidth=60)
        self.repository_tree.grid(row=1, column=0, sticky="nsew")
        for direction, axis, row, column, sticky in (("vertical", "y", 1, 1, "ns"), ("horizontal", "x", 2, 0, "ew")):
            bar = ttk.Scrollbar(frame, orient=direction, command=getattr(self.repository_tree, axis + "view"))
            bar.grid(row=row, column=column, sticky=sticky)
            self.repository_tree.configure(**{axis + "scrollcommand": bar.set})
        self.repository_details = ttk.Label(frame, wraplength=810, justify="left")
        self.repository_details.grid(row=3, column=0, sticky="ew", pady=10)
        self.repository_tree.bind("<<TreeviewSelect>>", self._show_repository)

    def _open_catalog(self) -> None:
        try:
            _open_path(self.catalog_path)
        except OSError as error:
            messagebox.showerror("No se pudo abrir el catálogo", str(error), parent=self.root)

    def _show_repository(self, _event=None) -> None:
        selected = self.repository_tree.selection()
        if selected:
            self.repository_details.configure(text=self.repository_info.get(selected[0], ""))

    def _render_catalog(self, catalog: MicroserviceCatalog) -> None:
        tree = self.repository_tree
        tree.delete(*tree.get_children())
        self.repository_info = {}
        repos = {item.repository_id: item.repository_path for item in catalog.configuration_repositories}
        for service in catalog.services:
            item = tree.insert("", END, text=service.display_name, open=True,
                               values=(service.java_version or "—", "", str(service.repository_path), ""))
            roots = ", ".join(map(str, service.source_roots))
            self.repository_info[item] = f"{service.service_id} · {service.description}\nFuentes Java: {roots}"
            for name, env in sorted(service.environments.items()):
                folder = repos.get(env.configuration_repository_id)
                files = [str(f) for f in env.config_files]
                config = " · ".join(([str(folder)] if folder else []) + files) or "Configuración del servicio"
                row = tree.insert(item, END, text=name, values=("", ", ".join(env.profiles), str(service.repository_path), config))
                self.repository_info[row] = f"{service.display_name} · {name} · {env.configuration_repository_id or 'local'}\n{config}"
        self.repository_details.configure(text="Selecciona un servicio o entorno para consultar sus rutas.")

    def _reset_review(self, *_args):
        self.reviewed_snapshot = None
        self.confirmation = None
        self.accept_partial.set(False)
        self.accept_partial_button.configure(state="disabled")
        self.review_approver.set(getpass.getuser())
        self.note.delete("1.0", END)

    def _case_path(self) -> Path:
        value = self.review_case.get().strip()
        if not value or not Path(value).expanduser().is_dir():
            raise ValueError("Selecciona la carpeta del caso.")
        return Path(value).expanduser().resolve()

    def _copy_case_prompt(self):
        try:
            text = agent_prompt(self._case_path())
            note = self.note.get("1.0", END).strip()
            if note:
                text += "\nObservaciones de la persona revisora: " + note
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.review_status.configure(text="Solicitud v2 copiada. Pégala en Copilot Chat y selecciona el coordinador.")
        except Exception as error:
            messagebox.showerror("No se pudo preparar la solicitud", str(error), parent=self.root)

    def _import_feedback(self):
        try:
            folder = self._case_path()
            if not (folder / HANDOFF).is_file():
                raise ValueError("Este paquete requiere refinamiento mediante agent-case.")
            from .review.refinement import editable
            editable(folder)
            from .gui_proposal import ProposalDialog
            ProposalDialog(self, folder, PROJECT_ROOT / "templates/camunda7")
        except Exception as error:
            messagebox.showerror("Comparar propuesta", str(error), parent=self.root)

    def _apply_feedback(self, folder, raw):
        if folder != self._case_path():
            raise ValueError("El caso seleccionado cambió.")
        import_response(folder, raw, PROJECT_ROOT / "templates/camunda7")
        (folder / "refinements/decision.pending").unlink(missing_ok=True)
        self._agent_review()

    def _open_report(self):
        try:
            path = self._case_path() / REPORT
            if not path.is_file():
                raise ValueError("Prepara el borrador o envíalo a revisión para obtener el informe v2.")
            _open_path(path)
        except Exception as error:
            messagebox.showerror("No se pudo abrir el informe", str(error), parent=self.root)

    def _revision(self):
        from tkinter.simpledialog import askstring
        try:
            source = self._case_path()
            reason = askstring("Solicitar cambios", "¿Qué debe corregirse en la nueva versión?", parent=self.root)
            if not reason:
                return
            folder = new_revision(source, reason, PROJECT_ROOT / "templates/camunda7")
            self._resume(folder)
        except Exception as error:
            messagebox.showerror("Nueva revisión", str(error), parent=self.root)

    def _agent_review(self):
        folder = self._case_path()
        bundle = paths(folder, PROJECT_ROOT / "templates/camunda7")
        graph, _ = validate_case(folder)
        submitted, approved = record_paths(bundle[0])
        self._reset_review()
        if not submitted.exists() and not (folder / REPORT).exists():
            report_case(folder, bundle[3])
        if submitted.exists():
            _, digest = check_review(*bundle)
            self.reviewed_snapshot = (folder, digest)
        decision = verify_v2(*bundle) if approved.exists() else None
        self._populate_review(folder, graph, submitted.exists(), bool(decision))
        if decision:
            self.preview_button.pack_forget()
        elif not self.preview_button.winfo_manager():
            self.preview_button.pack(side="left", padx=4)
        self.last_case_dir = folder
        from .review.refinement import read
        scope = read(folder / "analysis/scope.json") if (folder / "analysis/scope.json").is_file() else {}
        environment = scope.get("environment", "—")
        self.case_summary = f"{graph.name} · v{graph.version} · {environment} · " + " / ".join(p.name for p in graph.participants)
        coverage = "parcial" if graph.coverage == "PARTIAL" else "completa"
        state = "Versión aprobada" if decision else "Versión fijada" if submitted.exists() else "Borrador editable"
        self.review_status.configure(text=f"{state} · Cobertura {coverage}. Selecciona una fila para ver su evidencia.")
        if decision:
            self._show_output(graph, decision, folder / "bpmn" / f"v{graph.version}.bpmn")
        else:
            self._show(3)

    def _back(self):
        if self.step == 4:
            (self._case_path() / "refinements/decision.pending").unlink(missing_ok=True)
        self.accept_partial.set(False)
        self._show(3)

    def _decision(self):
        try:
            folder = self._case_path()
            bundle = paths(folder, PROJECT_ROOT / "templates/camunda7")
            if record_paths(bundle[0])[1].exists():
                self._agent_review()
                return
            graph, _ = validate_case(folder)
            self.confirmation = self._current_package(folder)
            self.accept_partial.set(False)
            partial = graph.coverage == "PARTIAL"
            if partial:
                self.accept_partial_button.pack(side="bottom", anchor="w", pady=8)
                self.accept_partial_button.configure(state="normal")
            else:
                self.accept_partial_button.pack_forget()
            self.decision_summary.configure(text=f"Decisión local de {self.review_approver.get()} · "
                                            + ("Cobertura parcial" if partial else "Cobertura completa"))
            show_text(self.decision_text, (folder / REPORT).read_text(encoding="utf-8"))
            # Navigation hint only. It never grants approval or freezes the model.
            if not record_paths(bundle[0])[0].exists():
                (folder / "refinements/decision.pending").touch()
            self._show(4)
        except Exception as error:
            messagebox.showerror("Revisa la versión", str(error), parent=self.root)

    def _current_package(self, folder):
        from .review.agent_case import package
        from .review.workspace import fingerprint
        return folder, fingerprint(folder / MODEL), package(folder)

    def _approve_agent_case(self):
        folder = self._case_path()
        bundle = paths(folder, PROJECT_ROOT / "templates/camunda7")
        submitted, _ = record_paths(bundle[0])
        graph, _ = validate_case(folder)
        partial = graph.coverage == "PARTIAL"
        if partial and not self.accept_partial.get():
            raise ValueError("Revisa los pendientes y acepta expresamente la cobertura parcial.")
        approver = self.review_approver.get().strip()
        if not approver:
            raise ValueError("Falta el usuario local.")
        frozen = submitted.exists()
        if frozen:
            _, digest = check_review(*bundle)
            if self.reviewed_snapshot != (folder, digest):
                raise ValueError("Revisa primero esta versión.")
        if self.step != 4 or self.confirmation != self._current_package(folder):
            raise ValueError("Cambió el borrador. Vuelve a revisar el informe.")
        if not messagebox.askyesno("Aprobar versión", f"¿Apruebas {graph.name} v{graph.version} como {approver}?\\n"
                                   "Se fijará esta versión y se habilitará la generación definitiva.", parent=self.root):
            return
        if self.confirmation != self._current_package(folder):
            raise ValueError("Cambió el borrador. Vuelve a revisar el informe.")
        if not frozen:
            review_case(folder, bundle[3])
            _, digest = check_review(*bundle)
            if self.confirmation != self._current_package(folder):
                raise ValueError("El paquete ha cambiado. Revisa la versión fijada.")
        approve_v2(*bundle, approver, review_digest=digest, accept_partial=partial)
        (folder / "refinements/decision.pending").unlink(missing_ok=True)
        self._agent_review()

    def _open_in_code(self, file):
        if not file.is_file():
            raise ValueError(f"No se encontró el diagrama: {file}")
        binary = shutil.which("code") or shutil.which("code-insiders")
        if not binary:
            raise ValueError(f"Instala el comando code de VS Code en el PATH. Puedes abrir el archivo en VS Code desde {file}")
        subprocess.Popen([binary, "--reuse-window", str(file)])

    def _preview(self):
        try:
            from .bpmn.generator_v2 import preview_bpmn_v2
            folder = self._case_path()
            if record_paths(folder / MODEL)[1].exists():
                self._open_final()
                return
            draft = preview_bpmn_v2(folder, PROJECT_ROOT / "templates/camunda7")
            self._open_in_code(draft)
            self.review_status.configure(text=f"Borrador · {draft.name}. Vuelve a abrirlo en VS Code después de cada ajuste.")
        except Exception as error:
            messagebox.showerror("Borrador BPMN", str(error), parent=self.root)

    def _open_final(self):
        try:
            folder = self._case_path()
            verify_v2(*paths(folder, PROJECT_ROOT / "templates/camunda7"))
            graph, _ = validate_case(folder)
            self._open_in_code(folder / "bpmn" / f"v{graph.version}.bpmn")
        except Exception as error:
            messagebox.showerror("Abrir BPMN", str(error), parent=self.root)

    def _generate_agent_bpmn(self):
        folder = self._case_path()
        bundle = paths(folder, PROJECT_ROOT / "templates/camunda7")
        verify_v2(*bundle)
        graph, _ = validate_case(folder)
        output = folder / "bpmn" / f"v{graph.version}.bpmn"
        if output.exists():
            raise ValueError(f"El BPMN ya existe: {output}")
        if messagebox.askyesno("Generar BPMN", f"¿Generar {graph.name} v{graph.version}?", parent=self.root):
            generate_bpmn_v2(bundle[0], output, *bundle[1:], version=graph.version)
            self._agent_review()

    def _choose_review_case(self) -> None:
        selected = filedialog.askdirectory(parent=self.root, title="Seleccionar carpeta del caso", initialdir=str(self.last_case_dir.parent if self.last_case_dir else self.work_root))
        if selected:
            self._resume(Path(selected).resolve())

    def _review_candidate_path(self) -> Path:
        model = self._case_path() / MODEL
        if not model.is_file():
            raise ValueError("Falta modeling/candidate.toon. Prepara un caso v2 desde Análisis.")
        return model

    def _approve_review_model(self):
        try:
            self._approve_agent_case()
        except Exception as error:
            messagebox.showerror("No se pudo aprobar", str(error), parent=self.root)

    def _generate_review_bpmn(self):
        try:
            self._generate_agent_bpmn()
        except Exception as error:
            messagebox.showerror("No se pudo generar BPMN", str(error), parent=self.root)

    def _build_indices_tab(self, notebook: ttk.Notebook) -> None:
        frame = ttk.Frame(notebook, padding=16)
        notebook.add(frame, text="Índices")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        columns = ("service", "fingerprint", "project", "status")
        self.index_tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        for column, title, width in (
            ("service", "Microservicio", 230), ("fingerprint", "Huella de fuente", 160),
            ("project", "Proyecto cgr", 250), ("status", "Estado", 110),
        ):
            self.index_tree.heading(column, text=title)
            self.index_tree.column(column, width=width, minwidth=80)
        self.index_tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.index_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.index_tree.configure(yscrollcommand=scrollbar.set)
        self.index_tree.bind("<Double-1>", lambda event: self._open_selected_index())
        actions = ttk.Frame(frame)
        actions.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(actions, text="Actualizar", command=self._refresh_index_view).pack(side="left")
        ttk.Button(actions, text="Abrir índice", command=self._open_selected_index).pack(side="left", padx=8)
        self.index_status = ttk.Label(frame, text="", wraplength=780)
        self.index_status.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self._index_paths: dict[str, Path] = {}
        notebook.bind("<<NotebookTabChanged>>", lambda event: self._refresh_index_view() if notebook.select() == str(frame) else None, add="+")

    def _refresh_index_view(self) -> None:
        try:
            self._render_index_entries(list_registered_indices(graph_root()))
        except OSError as error:
            LOG.error("No se pudo listar índices: tipo=%s", type(error).__name__)
            self.index_status.configure(text="No se pudo consultar el almacén de índices.")

    def _render_index_entries(self, entries: list[dict]) -> None:
        for item in self.index_tree.get_children():
            self.index_tree.delete(item)
        self._index_paths = {}
        for number, entry in enumerate(entries):
            item_id = f"index-{number}"
            self._index_paths[item_id] = entry["directory"]
            self.index_tree.insert("", END, iid=item_id, values=(
                entry["service_id"], entry["source_fingerprint"][:12], entry["project_name"],
                "Registrado" if entry["status"] == "REGISTERED" else "Sin base",
            ))
        self.index_status.configure(text=f"Índices registrados: {len(entries)}. La fuente y la base se validan al usarlos.")

    def _open_selected_index(self) -> None:
        selected = self.index_tree.selection()
        path = self._index_paths.get(selected[0]) if selected else None
        if path and path.is_dir():
            _open_path(path)

    def _choose_har(self) -> None:
        selected = filedialog.askopenfilename(
            title="Seleccionar archivo HAR",
            filetypes=(("HAR/JSON", "*.har *.json"), ("Todos los archivos", "*.*")),
        )
        if selected:
            self.har_path = Path(selected)
            self.har_display.configure(text=str(self.har_path))

    def _choose_dynatrace(self) -> None:
        selected = filedialog.askopenfilenames(
            title="Seleccionar exportaciones Dynatrace",
            filetypes=(("CSV/JSON", "*.csv *.json"), ("Todos los archivos", "*.*")),
        )
        existing = {path.resolve() for path in self.dynatrace_paths}
        for value in selected:
            path = Path(value).resolve()
            if path not in existing:
                self.dynatrace_paths.append(path)
                self.dyn_list.insert(END, str(path))

    def _remove_dynatrace(self) -> None:
        for index in reversed(self.dyn_list.curselection()):
            self.dyn_list.delete(index)
            del self.dynatrace_paths[index]

    def _load_project_catalog(self) -> MicroserviceCatalog:
        return project_services(self.catalog_path)

    def _refresh_catalog(self) -> None:
        try:
            catalog = self._load_project_catalog()
        except Exception as error:
            self.run_button.configure(state="disabled")
            messagebox.showerror("Catálogo inválido", str(error))
            return
        self.run_button.configure(state="normal")
        self.catalog = catalog
        selected_ids = set(self._selected_service_ids()) if hasattr(self, "_service_ids") else set()
        self.service_list.delete(0, END)
        self._service_ids = []
        for service in catalog.services:
            self.service_list.insert(END, f"{service.display_name} ({service.service_id})")
            self._service_ids.append(service.service_id)
            if service.service_id in selected_ids:
                self.service_list.selection_set(END)
        self._refresh_environments()
        if hasattr(self, "repository_tree"):
            self._render_catalog(catalog)

    def _refresh_environments(self, _event=None) -> None:
        catalog = self.catalog
        selected_ids = self._selected_service_ids()
        self.service_count.configure(text=f"{len(selected_ids)} seleccionados")
        if MODE_LABELS[self.mode.get()] is not CaseMode.ENDPOINT_ONLY:
            selected_ids = []
        by_id = {service.service_id: service for service in catalog.services}
        if not selected_ids:
            values = sorted({name for service in catalog.services for name in service.environments})
        else:
            environment_sets = [set(by_id[item].environments) for item in selected_ids if item in by_id]
            values = sorted(set.intersection(*environment_sets)) if environment_sets else []
        current = self.environment.get()
        self.environment.configure(values=values)
        if current in values:
            self.environment.set(current)
        else:
            self.environment.set("")
        self._update_privacy_note()

    def _selected_service_ids(self) -> list[str]:
        return [self._service_ids[index] for index in self.service_list.curselection()]

    def _run(self) -> None:
        LOG.info("Solicitud de preparación recibida desde la GUI")
        try:
            mode = MODE_LABELS[self.mode.get()]
            selected = self._selected_service_ids() if mode is CaseMode.ENDPOINT_ONLY else []
            if mode is CaseMode.ENDPOINT_ONLY and not selected:
                raise ValueError("Selecciona al menos un microservicio para analizar el endpoint")
            if not self.environment.get():
                raise ValueError("Selecciona el entorno del caso")
            request = CaseRequest(
                mode=mode,
                har_path=self.har_path if mode is CaseMode.HAR_AND_DYNATRACE else None,
                dynatrace_paths=self.dynatrace_paths if mode in {CaseMode.HAR_AND_DYNATRACE, CaseMode.DYNATRACE_ONLY} else [],
                endpoint=(self.endpoint.get().strip() or None) if mode is CaseMode.ENDPOINT_ONLY else None,
                http_method=self.http_method.get(),
                service_ids=selected,
                environment=self.environment.get() or None,
            )
            if mode is CaseMode.HAR_AND_DYNATRACE and not self.har_path:
                raise ValueError("Selecciona el archivo HAR")
        except Exception as error:
            LOG.warning("Validación de entradas fallida: tipo=%s", type(error).__name__)
            messagebox.showerror("Revisa los datos de entrada", str(error))
            return

        try:
            catalog = self._load_project_catalog()
            if catalog != self.catalog:
                raise ValueError("El catálogo cambió. Recarga el YAML antes de continuar.")
            active = {service.service_id for service in catalog.services if request.environment in service.environments}
            if not active or not set(selected).issubset(active):
                raise ValueError("Recarga el catálogo y selecciona servicios del entorno actual.")
        except Exception as error:
            messagebox.showerror("Revisa el catálogo del proyecto", str(error))
            return
        destination = self.work_root
        LOG.debug("Solicitud validada: escenario=%s, entorno=%s, archivos_dynatrace=%d, har=%s", mode.value, request.environment, len(request.dynatrace_paths), bool(request.har_path))
        frontend = self.java_frontend.get()
        self.review_case.set("")
        self.last_case_dir = None
        self._show(2)
        self.recover.pack_forget()
        self.run_button.configure(state="disabled")
        self.open_button.configure(state="disabled")
        self.progress.configure(value=0)
        self.progress.grid()
        self.status.configure(text="Preparando análisis… (0%)")
        self.subtitle.configure(text=f"{request.environment} · {self.mode.get()} · Análisis local")
        def worker() -> None:
            try:
                manifest, case_dir = run_case(
                    request, work_root=destination, catalog_path=self.catalog_path, prepare_v2=True,
                    java_frontend=frontend,
                    on_graph_start=lambda path: self.root.after(0, lambda: self._graph_started(path)),
                    on_progress=lambda update: self.root.after(
                        0, lambda update=update: self._update_progress(update)
                    ),
                )
                self.root.after(0, lambda: self._finished(manifest.case_id, case_dir, None, manifest.summary))
            except Exception as error:
                LOG.error("Error al preparar el caso: tipo=%s", type(error).__name__)
                LOG.debug("Pila de ejecución:\n%s", "".join(traceback.format_tb(error.__traceback__)))
                self.root.after(0, lambda error=error: self._finished(None, None, error, None))

        threading.Thread(target=worker, daemon=True).start()

    def _update_progress(self, update: dict) -> None:
        fraction = update.get("fraction", 0.0)
        if type(fraction) not in {int, float}:
            return
        percent = round(max(0.0, min(1.0, fraction)) * 100)
        self.progress.configure(value=percent)
        message = update.get("message")
        if isinstance(message, str):
            self.status.configure(text=f"{message} ({percent}%)")

    def _graph_started(self, case_dir: Path) -> None:
        LOG.info("Evidencia base preparada; comienza el grafo: caso=%s", case_dir.name)
        self.last_case_dir = case_dir
        self.headline.configure(text=case_dir.name)
        self.open_button.configure(state="disabled")
        self.status.configure(text="Evidencia preparada. Indexando el grafo estático de los servicios seleccionados…")

    def _finished(self, case_id: str | None, case_dir: Path | None, error: Exception | None, summary: dict | None) -> None:
        self.run_button.configure(state="normal")
        if error:
            self.recover.pack(anchor="w")
            self.input_status.configure(text="Revisa los datos y vuelve a preparar el caso.")
            self.status.configure(text="El análisis no pudo completarse; revisa la configuración del caso.")
            messagebox.showerror("Error de análisis", str(error))
            return
        self.progress.configure(value=100)
        self.last_case_dir = case_dir
        if case_dir is not None:
            if (case_dir / MODEL).is_file():
                self._resume(case_dir)
                if self.step == 2:
                    self.recover.pack(anchor="w")
            else:
                self.recover.pack(anchor="w")
        self.open_button.configure(state="normal")
        summary = summary or {}
        LOG.info("GUI recibió resultado: caso=%s, servicios=%s, grafo=%s", case_id, summary.get("service_count", 0), summary.get("graph_status", "UNKNOWN"))
        self.status.configure(
            text=f"Caso {case_id}: {summary.get('dynatrace_records', 0)} registros, "
                 f"{summary.get('service_count', 0)} servicios, {summary.get('route_matches', 0)} rutas Java. "
                 f"{summary.get('graph_message', '')}"
        )
        warnings = []
        observations = []
        if summary.get("graph_status") in {"PARTIAL", "FAILED", "UNAVAILABLE"}:
            target = observations if summary.get("graph_status") == "PARTIAL" and summary.get("graph_severity") == "INFO" else warnings
            target.append(str(summary.get("graph_message", "Grafo incompleto.")))
        if summary.get("unresolved_components"):
            names = summary.get("unresolved_component_names")
            details = f" ({names})" if names else ""
            warnings.append(
                f"Componentes sin resolver: {summary['unresolved_components']}{details}. "
                "Si son internos, revisa sus nombres y alias en el catálogo. "
                "Si son externos, quedan pendientes de confirmar con evidencia."
            )
        if summary.get("missing_repository_services") or summary.get("missing_environment_services"):
            warnings.append("Hay servicios sin repositorio o configuración para el entorno. Revisa el catálogo y el contexto.")
        if summary.get("unstable_source_services"):
            warnings.append("Hay servicios cuya fuente no pudo verificarse durante el análisis.")
        if summary.get("records_without_component"):
            warnings.append(f"Registros sin componente: {summary['records_without_component']}.")
        if summary.get("sql_structures_unparsed"):
            observations.append(
                f"SQL: {summary['sql_structures_unparsed']} consulta(s) sin estructura completa; "
                "se conservaron las referencias y las tablas detectadas."
            )
        if warnings:
            LOG.warning("Caso preparado con limitaciones: cantidad=%d", len(warnings))
            messagebox.showwarning("Caso preparado con advertencias", "\n".join(warnings + observations), parent=self.root)
        elif observations:
            LOG.info("Caso preparado con observaciones: cantidad=%d", len(observations))
            messagebox.showinfo("Caso preparado con observaciones", "\n".join(observations), parent=self.root)

    def _open_case(self) -> None:
        if self.last_case_dir and self.last_case_dir.is_dir():
            _open_path(self.last_case_dir)


class ProjectChooser:
    """Only expose the analysis notebook after the selected catalog is usable."""

    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("BPMN AS-IS · Abrir proyecto")
        root.geometry("820x415")
        self.frame = ttk.Frame(root, padding=28)
        self.frame.pack(fill="both", expand=True)
        header = ttk.Frame(self.frame)
        header.pack(fill="x")
        self.theme_button = theme_button(header, root)
        self.theme_button.pack(side="right")
        ttk.Label(header, text="Abrir proyecto", font=("", 18, "bold")).pack(side="left")
        ttk.Label(self.frame, text="Selecciona la carpeta externa donde guardarás los casos, el contexto y la configuración.",
                  wraplength=720).pack(anchor="w", pady=(8, 16))
        row = ttk.Frame(self.frame)
        row.pack(fill="x")
        self.path = tk.StringVar(value=os.getenv("AS_IS_PROJECT_DIR", ""))
        ttk.Entry(row, textvariable=self.path, state="readonly").pack(side="left", expand=True, fill="x")
        ttk.Button(row, text="Elegir carpeta…", command=self.choose).pack(side="right", padx=(8, 0))
        self.note = ttk.Label(self.frame, text="Si es un proyecto nuevo, crea la plantilla y completa las rutas antes de continuar.",
                              wraplength=720, justify="left")
        self.note.pack(fill="x", pady=18)
        controls = ttk.Frame(self.frame)
        controls.pack(side="bottom", fill="x")
        ttk.Button(controls, text="Crear o abrir YAML", command=self.edit).pack(side="left")
        ttk.Button(controls, text="Validar y abrir proyecto", command=self.start, bootstyle="primary").pack(side="right")

    def choose(self):
        selected = filedialog.askdirectory(parent=self.root, title="Carpeta externa del proyecto", mustexist=True)
        if selected:
            self.path.set(selected)
            self.note.configure(text="Catálogo: config/microservices.yml. Revisa servicios y repositorios de configuración por entorno.")

    def directory(self) -> Path:
        if not self.path.get():
            raise ValueError("Elige la carpeta de proyecto.")
        return Path(self.path.get())

    def edit(self):
        try:
            catalog = prepare_catalog(self.directory())
            self.note.configure(text=f"Edita y guarda {catalog}. Después valida el proyecto.")
            _open_path(catalog)
        except Exception as error:
            messagebox.showerror("No se pudo preparar el catálogo", str(error), parent=self.root)

    def start(self):
        previous = {key: os.environ.get(key) for key in ("AS_IS_PROJECT_DIR", "CGR_WORK_ROOT")}
        try:
            project = activate_project(self.directory())
        except Exception as error:
            self.note.configure(text="Corrige el YAML y vuelve a validar. " + str(error)[:260])
            messagebox.showerror("Proyecto pendiente de configuración", str(error), parent=self.root)
            return
        try:
            if not prepare_github(project, self._choose_github):
                self._restore_environment(previous)
                return
        except Exception as error:
            self._restore_environment(previous)
            messagebox.showerror("No se pudo preparar .github", str(error), parent=self.root)
            return
        self.frame.destroy()
        AnalyzerWindow(self.root)

    @staticmethod
    def _restore_environment(previous):
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _choose_github(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Configuración de agentes")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        content = ttk.Frame(dialog, padding=20)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text="La carpeta .github del proyecto es diferente de la del analizador.",
                  wraplength=480).pack(anchor="w")
        ttk.Label(content, text="Reemplazar elimina toda la configuración actual de .github, incluidos "
              "agentes, instrucciones y workflows. Conservarla puede dejar agentes del analizador no disponibles. "
              "Si recuerdas la decisión, se aplicará también a diferencias futuras.",
                  wraplength=480, justify="left").pack(anchor="w", pady=(10, 12))
        remember = tk.BooleanVar(master=dialog, value=False)
        ttk.Checkbutton(content, text="No volver a preguntar para este proyecto", variable=remember).pack(anchor="w")
        buttons = ttk.Frame(content)
        buttons.pack(fill="x", pady=(16, 0))
        result = []

        def finish(decision):
            if decision:
                result.append((decision, remember.get()))
            dialog.destroy()

        ttk.Button(buttons, text="Cancelar", command=lambda: finish(None)).pack(side="right")
        ttk.Button(buttons, text="Conservar", command=lambda: finish("keep")).pack(side="right", padx=8)
        ttk.Button(buttons, text="Reemplazar", command=lambda: finish("replace"), bootstyle="danger").pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        dialog.grab_set()
        self.root.wait_window(dialog)
        return result[0] if result else None


def main() -> None:
    configure_console_logging()
    LOG.info("Iniciando ventana de análisis")
    root = bootstrap.Window(themename=DARK_THEME)
    ProjectChooser(root)
    root.mainloop()


if __name__ == "__main__":
    main()
