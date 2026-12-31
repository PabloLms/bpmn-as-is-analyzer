"""Case-oriented screens for the local analyzer."""
import json
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk, END, messagebox
from pathlib import Path
from datetime import datetime

from .review.agent_case import REPORT, pending_groups
from .review.refinement import read
from .review.workspace import PROPOSAL
from .review.approval_v2 import record_paths


STEPS = ("Ingresar datos", "Ejecutar análisis", "Revisar hallazgos", "Aprobar", "Generar resultado")
SHORT_STEPS = ("Datos", "Análisis", "Hallazgos", "Aprobar", "Resultado")
TITLE = ("Segoe UI Semibold", 16)


DARK_THEME = "darkly"
LIGHT_THEME = "flatly"


def dark_mode(root):
    return root.style.theme_use() == DARK_THEME


def theme_button(parent, root, refresh=None):
    """Reuse the window's active theme across project selection and the five steps."""
    def toggle():
        root.style.theme_use(LIGHT_THEME if dark_mode(root) else DARK_THEME)
        update()
        if refresh:
            refresh()

    def update():
        switch.configure(text="Usar tema claro" if dark_mode(root) else "Usar tema oscuro")

    switch = ttk.Button(parent, command=toggle, bootstyle="primary")
    update()
    return switch


def button(parent, title, action, style="secondary"):
    widget = ttk.Button(parent, text=title, command=action, bootstyle=style)
    widget.pack(side="left", padx=(0, 7), pady=4)
    return widget


def show_text(widget, content):
    widget.configure(state="normal")
    widget.delete("1.0", END)
    widget.insert(END, content)
    widget.configure(state="disabled")


def text_panel(frame):
    panel = tk.Text(frame, wrap="word", height=6, width=24, state="disabled", relief="flat",
                    font=("Segoe UI", 10), padx=12, pady=10, spacing3=5)
    scroll = ttk.Scrollbar(frame, command=panel.yview)
    panel.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    panel.pack(fill="both", expand=True)
    return panel


class CaseScreens:
    def _resize_workflow(self, event):
        if event.widget != self.body or event.width < 100 or event.height < 100:
            return
        # Use the space left by the sidebar, including when it changes on high-DPI screens.
        width = event.width
        scale = min(1.65, max(1.0, min(width / 880, self.root.winfo_height() / 680)))
        size = round(17 * scale)
        thickness = round(8 * scale)
        column = width // len(STEPS)
        layout = (size, thickness, column)
        if layout == self._last_layout:
            return
        self._last_layout = layout
        self.step_font.configure(size=-size)
        self.current_font.configure(size=-size)
        self.sidebar_font.configure(size=-round(17 * scale))
        self.heading_font.configure(size=-round(24 * scale))
        self.reading_font.configure(size=-round(16 * scale))
        self.metric_font.configure(size=-round(15 * scale))
        self.headline.configure(wraplength=width - 10)
        self.subtitle.configure(wraplength=width - 10, font=self.reading_font)
        self.review_status.configure(wraplength=width - 10, font=self.reading_font)
        self.status.configure(font=self.reading_font, wraplength=width - 10)
        self.metrics.configure(wraplength=max(310, width - self.review_title.winfo_reqwidth() - 35))
        self._style_tree(scale)
        for bar, label in self.markers:
            bar.configure(height=thickness)
            label.configure(wraplength=column - 10, padding=(0, round(10 * scale)))
        self._draw_markers()

    def _style_tree(self, scale):
        self.tree_style.configure("Review.Treeview", font=self.reading_font,
                                  rowheight=self.reading_font.metrics("linespace") + round(12 * scale))

    def _draw_markers(self):
        if not isinstance(self.step, int):
            return
        available = self._last_layout[2] - 10 if self._last_layout else self.root.winfo_width() // len(STEPS)
        titles = STEPS
        if any(self.current_font.measure(f"{i}  {name}") > available for i, name in enumerate(STEPS, 1)):
            titles = SHORT_STEPS
        for i, (bar, label) in enumerate(self.markers, 1):
            active = i == self.step
            done, current, waiting = (("#54d9a1", "#b7abff", "#aebbd1") if dark_mode(self.root)
                                      else ("#198754", "#5039cd", "#546580"))
            color = done if i < self.step else current if active else waiting
            bar.configure(bg=color)
            label.configure(text=f"{'✓' if i < self.step else i}  {titles[i-1]}", foreground=color,
                            font=self.current_font if active else self.step_font)

    def _build_shell(self):
        self.step = 1
        self._last_layout = None
        self.step_font = tkfont.Font(root=self.root, family="Segoe UI", size=-16)
        self.current_font = tkfont.Font(root=self.root, family="Segoe UI", size=-16, weight="bold")
        self.sidebar_font = tkfont.Font(root=self.root, family="Segoe UI", size=-17)
        self.heading_font = tkfont.Font(root=self.root, family="Segoe UI Semibold", size=-24)
        self.reading_font = tkfont.Font(root=self.root, family="Segoe UI", size=-16)
        self.metric_font = tkfont.Font(root=self.root, family="Segoe UI", size=-15)
        self.tree_style = ttk.Style(self.root)
        self.confirmation = None
        self.pages = {}
        self.nav = []
        self.review_case = tk.StringVar()
        self.review_approver = tk.StringVar()
        self.accept_partial = tk.BooleanVar()
        self.reviewed_snapshot = None
        self.review_case.trace_add("write", self._reset_review)
        rail = self.rail = tk.Frame(self.root, padx=10, pady=22)
        rail.pack(side="left", fill="y")
        self.brand = tk.Label(rail, text="BPMN Analyzer", font=("Segoe UI Semibold", -20))
        self.brand.pack(anchor="w", padx=8, pady=(0, 26))
        for label, action in (("＋  Nuevo análisis", self._new_analysis),
                              ("Mis análisis", self._list_cases), ("Configuración", self._settings)):
            nav = tk.Button(rail, text=label, command=action, anchor="w", relief="flat",
                            padx=12, pady=10, bg="#14223e", fg="white", activebackground="#4338ca",
                            activeforeground="white", font=self.sidebar_font, cursor="hand2")
            nav.pack(fill="x", pady=3)
            self.nav.append(nav)
        self.project_title = tk.Label(rail, text=self.project.name, wraplength=155)
        self.project_title.pack(side="bottom")
        self.theme_button = theme_button(rail, self.root, self._switch_palette)
        self.theme_button.pack(side="bottom", fill="x", pady=14)
        main = ttk.Frame(self.root, padding=(20, 16))
        main.pack(fill="both", expand=True)
        self.headline = ttk.Label(main, font=self.heading_font, wraplength=765)
        self.headline.pack(anchor="w")
        self.subtitle = ttk.Label(main, wraplength=780)
        self.subtitle.pack(anchor="w", pady=(4, 12))
        self.steps = ttk.Frame(main)
        self.steps.pack(fill="x")
        self.markers = []
        for i, title in enumerate(STEPS):
            self.steps.columnconfigure(i, weight=1, uniform="step")
            cell = ttk.Frame(self.steps)
            cell.grid(row=0, column=i, sticky="ew")
            bar = tk.Frame(cell, height=8)
            bar.pack(fill="x", padx=1)
            label = ttk.Label(cell, text=title, anchor="center", font=self.step_font, justify="center", padding=(0, 10))
            label.pack(fill="x")
            self.markers.append((bar, label))
        self.body = ttk.Frame(main, padding=(0, 12, 0, 0))
        self.body.pack(fill="both", expand=True)
        for key in (1, 2, 3, 4, 5, "cases", "settings"):
            self.pages[key] = ttk.Frame(self.body)
        settings = ttk.Notebook(self.pages["settings"])
        settings.pack(fill="both", expand=True)
        self._build_repositories_tab(settings)
        self._build_indices_tab(settings)
        self._build_case_list()
        self._build_case_pages()
        self.body.bind("<Configure>", self._resize_workflow, add="+")
        self._show(1)
        return self.pages[1]

    def _switch_palette(self):
        self._style_tree(abs(int(self.reading_font.cget("size"))) / 16)
        self._refresh_theme()

    def _refresh_theme(self):
        dark = dark_mode(self.root)
        surface, ink, highlight = (("#141e34", "#f1f5ff", "#4538bd") if dark else
                                   ("#edf1fa", "#182743", "#ddd8ff"))
        self.rail.configure(bg=surface)
        self.brand.configure(bg=surface, fg=ink)
        self.project_title.configure(bg=surface, fg="#c7d2fe" if dark else "#475678")
        selected = 0 if self.step == 1 else 2 if self.step == "settings" else 1
        for i, nav in enumerate(self.nav):
            nav.configure(bg=highlight if i == selected else surface, fg=ink,
                          disabledforeground="#99a5bb" if dark else "#626f86",
                          state="disabled" if self.step == 2 else "normal")
        self._draw_markers()

    def _show(self, step):
        self.step = step
        self._refresh_theme()
        for page in self.pages.values():
            page.pack_forget()
        if isinstance(step, int):
            self.steps.pack(before=self.body, fill="x")
            title = self.last_case_dir.name if self.last_case_dir else "Caso"
            self.headline.configure(text={1: "Nuevo análisis", 2: "Analizando el caso"}.get(step, title))
            self.subtitle.configure(text=self.case_summary if step >= 3 else f"Proyecto activo · {self.project}")
        else:
            self.steps.pack_forget()
            self.headline.configure(text="Mis análisis" if step == "cases" else "Configuración")
            self.subtitle.configure(text=str(self.work_root if step == "cases" else self.project))
        self.pages[step].pack(fill="both", expand=True)

    def _new_analysis(self):
        self.review_case.set("")
        self.last_case_dir = None
        self.mode.current(0)
        self._update_scenario()
        self.har_path = None
        self.har_display.configure(text="Sin seleccionar")
        self.dynatrace_paths.clear()
        self.dyn_list.delete(0, END)
        self.endpoint.delete(0, END)
        self.service_list.selection_clear(0, END)
        self._refresh_environments()
        self.environment.set("")
        self._update_privacy_note()
        self.input_status.configure(text="El análisis se ejecutará en este equipo.")
        self.java_frontend.set("heuristic")
        self.http_method.current(0)
        self._show(1)

    def _settings(self):
        self._show("settings")

    def _build_case_list(self):
        frame = self.pages["cases"]
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(0, 10))
        button(actions, "Retomar análisis", self._resume_selected, "primary")
        button(actions, "Abrir otra carpeta…", self._choose_review_case)
        button(actions, "Actualizar", self._list_cases)
        self.cases = ttk.Treeview(frame, columns=("case", "environment", "state"), show="headings")
        for key, title, width in (("case", "Caso o revisión", 365), ("environment", "Entorno", 100), ("state", "Estado", 160)):
            self.cases.heading(key, text=title)
            self.cases.column(key, width=width)
        self.cases.bind("<Double-1>", self._resume_selected)
        scroll = ttk.Scrollbar(frame, command=self.cases.yview)
        self.cases.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.cases.pack(fill="both", expand=True)

    def _list_cases(self):
        active = self.review_case.get()
        self.cases.delete(*self.cases.get_children())
        models = set(self.work_root.glob("*/modeling/candidate.toon"))
        if active and (Path(active) / "modeling/candidate.toon").is_file():
            models.add(Path(active) / "modeling/candidate.toon")
        for folder in sorted(models, reverse=True):
            case = folder.parent.parent
            _, approved = record_paths(folder)
            state = "En revisión"
            if (case / "refinements/decision.pending").is_file():
                state = "Por aprobar"
            if approved.exists():
                state = "BPMN generado" if any((case / "bpmn").glob("v*.bpmn")) else "Aprobado"
            try:
                environment = read(case / "manifest.json").get("environment", "—")
            except (OSError, ValueError):
                environment = "Sin manifiesto"
            self.cases.insert("", END, iid=str(case), values=(case.name, environment, state))
        if active and self.cases.exists(active):
            self.cases.selection_set(active)
            self.cases.see(active)
        self._show("cases")

    def _resume_selected(self, event=None):
        if self.cases.selection():
            self._resume(Path(self.cases.selection()[0]))
        elif event is None:
            messagebox.showinfo("Mis análisis", "Selecciona un caso de la lista.", parent=self.root)

    def _resume(self, folder):
        old = self.review_case.get()
        self.review_case.set(str(folder))
        try:
            self._agent_review()
            if self.step == 3 and (folder / "refinements/decision.pending").is_file():
                self._decision()
        except Exception as error:
            self.review_case.set(old)
            messagebox.showerror("No se pudo retomar el caso", str(error), parent=self.root)

    def _build_case_pages(self):
        stage = self.pages[2]
        ttk.Label(stage, text="Extracción y correlación", font=TITLE).pack(anchor="w", pady=18)
        ttk.Label(stage, text="El analizador local prepara las evidencias y construye el modelo v2.").pack(anchor="w")
        progress_area = ttk.Frame(stage)
        progress_area.pack(fill="x", pady=18)
        progress_area.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress_area, maximum=100)
        self.progress.grid(row=0, column=0, sticky="ew")
        self.status = ttk.Label(progress_area, wraplength=660)
        self.status.grid(row=1, column=0, sticky="ew", pady=12)
        self.open_button = ttk.Button(stage, text="Abrir carpeta del caso", command=self._open_case, state="disabled")
        self.open_button.pack(anchor="w")
        self.recover = ttk.Button(stage, text="Volver a los datos", command=lambda: self._show(1))
        frame = self.pages[3]
        heading = ttk.Frame(frame)
        heading.pack(fill="x", pady=(0, 12))
        self.review_title = ttk.Label(heading, text="Revisar hallazgos", font=self.heading_font)
        self.review_title.pack(side="left")
        self.metrics = ttk.Label(heading, bootstyle="primary", font=self.metric_font, wraplength=455)
        self.metrics.pack(side="right", padx=(5, 0))
        self.review_status = ttk.Label(frame, wraplength=780)
        self.review_status.pack(anchor="w", pady=(0, 6))
        actions = ttk.Frame(frame)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        self.next_button = button(actions, "Ir a aprobación", self._decision, "primary")
        self.preview_button = button(actions, "Abrir borrador en VS Code", self._preview)
        button(actions, "Informe", self._open_report)
        self.revise_button = button(heading, "Nueva versión…", self._revision)
        tabs = ttk.Notebook(frame)
        tabs.pack(fill="both", expand=True)
        self.tables = {}
        for title in ("Hallazgos", "Cobertura", "Trazabilidad", "Historial"):
            page = ttk.Frame(tabs, padding=(0, 10))
            tabs.add(page, text=title)
            left = ttk.Frame(page)
            left.place(relwidth=.53, relheight=1)
            right = ttk.Frame(page)
            right.place(relx=.55, relwidth=.45, relheight=1)
            tree = ttk.Treeview(left, show="tree", selectmode="browse")
            tree.configure(style="Review.Treeview")
            tree.column("#0", width=150, stretch=True)
            scroll = ttk.Scrollbar(left, command=tree.yview)
            tree.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            tree.pack(fill="both", expand=True)
            detail = text_panel(right)
            detail.configure(font=self.reading_font)
            entries = {}
            def display(event, tree=tree, detail=detail, entries=entries):
                if tree.selection():
                    show_text(detail, entries.get(tree.selection()[0], ""))
            tree.bind("<<TreeviewSelect>>", display)
            self.tables[title] = (tree, detail, entries)
        self.feedback_page = ttk.Frame(tabs, padding=12)
        tabs.add(self.feedback_page, text="Ajustar con Copilot")
        self.tabs = tabs
        ttk.Label(self.feedback_page, text="Observaciones para el coordinador (opcional)", font=("Segoe UI", 12)).pack(anchor="w")
        self.note = tk.Text(self.feedback_page, height=4, width=48, wrap="word")
        self.note.pack(fill="x", pady=8)
        tools = ttk.Frame(self.feedback_page)
        tools.pack(anchor="w")
        button(tools, "Copiar solicitud para Copilot", self._copy_case_prompt)
        button(tools, "Comparar propuesta…", self._import_feedback)
        ttk.Label(self.feedback_page, text="Pega la solicitud en Copilot Chat con el coordinador. Compara el JSON localmente antes de seleccionar los cambios. Cada envío en el chat puede consumir cuota.", wraplength=640).pack(anchor="w", pady=12)

        decision = self.pages[4]
        ttk.Label(decision, text="Aprobar versión", font=TITLE).pack(anchor="w")
        self.decision_summary = ttk.Label(decision, wraplength=740)
        self.decision_summary.pack(anchor="w", pady=10)
        footer = ttk.Frame(decision)
        footer.pack(side="bottom", fill="x", pady=8)
        button(footer, "Volver a revisar", self._back)
        self.approve_button = button(footer, "Aprobar versión", self._approve_review_model, "primary")
        self.accept_partial_button = ttk.Checkbutton(decision, text="He leído los pendientes y acepto la cobertura parcial",
                                                     variable=self.accept_partial)
        self.accept_partial_button.pack(side="bottom", anchor="w", pady=8)
        self.decision_text = text_panel(decision)
        self.decision_text.configure(font=self.reading_font)

        results = self.pages[5]
        ttk.Label(results, text="Resultado", font=TITLE).pack(anchor="w")
        self.result_status = ttk.Label(results, wraplength=720)
        self.result_status.pack(anchor="w", pady=14)
        self.generate_button = button(results, "Generar BPMN", self._generate_review_bpmn, "primary")
        self.code_button = button(results, "Abrir en VS Code", self._open_final, "primary")
        self.directory_button = button(results, "Abrir carpeta del caso", self._open_case)
        self.consult = button(results, "Consultar revisión", self._back)
        self.consult.pack_forget()
        self.version_button = button(results, "Nueva versión…", self._revision)

    def _populate_review(self, folder, graph, frozen, approved):
        facts = {item["id"]: item for item in read(folder / "analysis/findings.toon")}
        coverage = read(folder / "analysis/coverage.toon")
        pending = [row for row in coverage if row["disposition"] == "PENDING"]
        gateways = sum(n.type.endswith("Gateway") for n in graph.nodes)
        tasks = sum(n.type.endswith("Task") or n.type in {"task", "subProcess"} for n in graph.nodes)
        self.metrics.configure(text=f"{tasks} actividades   ·   {gateways} compuertas   ·   "
                                    f"{len(graph.message_flows)} mensajes   ·   {len(pending)} pendientes")
        for tree, detail, entries in self.tables.values():
            tree.delete(*tree.get_children())
            entries.clear()
            show_text(detail, "")

        def insert(tab, title, body):
            tree, _, entries = self.tables[tab]
            entries[tree.insert("", END, text=title)] = body

        def sources(ids):
            blocks = []
            for uid in ids:
                fact = facts[uid]
                name = fact.get("label", fact.get("service", "Evidencia"))
                if fact.get("kind") in {"log_pending", "context_log", "soap"}:
                    name += f" · fila {fact.get('line')}"
                if fact.get("kind") in {"log_pending", "context_log"} and fact.get("note"):
                    name += "\n" + fact["note"]
                if fact.get("kind") == "feign_pending":
                    name += f" · fila {fact.get('line')}\n{fact.get('note', '')}"
                blocks.append(f"{name}\n{uid}\n\n" + json.dumps(fact, ensure_ascii=False, indent=2))
            return "\n\n".join(blocks)

        labels = {"PENDING": "Pendiente", "REPRESENTED": "Representado", "GROUPED": "Agrupado",
                  "TECHNICAL": "Técnico", "EXCLUDED": "Excluido"}
        for row in sorted(coverage, key=lambda r: r["disposition"] != "PENDING"):
            uid = row["evidence_id"]
            reason = row.get("reason") or "Evidencia vinculada al modelo"
            if facts[uid].get("kind") == "context_log":
                reason += "\nActividades de contexto: " + ", ".join(row["elements"])
            priority = labels.get(row["disposition"], row["disposition"])
            insert("Cobertura", f"{priority} · {facts[uid].get('label', uid[:12])}", reason + "\n\n" + sources([uid]))
        for title, ids in pending_groups(coverage, facts):
            insert("Hallazgos", "⚠  " + title, title + "\n\n" + sources(ids))
        if (folder / PROPOSAL).is_file():
            for note in read(folder / PROPOSAL)["findings"]:
                if not note.get("note"):
                    continue
                insert("Hallazgos", ("Por revisar · " if note.get("pending") else "Copilot · ") + note["note"],
                       note["note"] + "\n\n" + sources([note["evidence_id"]]))
        names = {node.id: node.name for node in graph.nodes}
        pools = {p.id: p.name for p in graph.participants}
        for node in graph.nodes:
            title = f"{node.id} · {node.name}"
            description = f"{pools[node.participant_id]} · {title}\n\n" + sources(node.evidence_ids)
            insert("Trazabilidad", title, description)
            if node.evidence_ids and node.type not in ("start", "end", "messageStart"):
                insert("Hallazgos", title, description)
        for edge in [*graph.message_flows, *graph.sequence_flows]:
            title = f"{names[edge.source_id]} → {names[edge.target_id]}"
            insert("Trazabilidad", title, title + "\n\n" + sources(edge.evidence_ids))
        for path in sorted((folder / "refinements/history").glob("*/review.md"), reverse=True):
            try:
                stamp = datetime.strptime(path.parent.name, "%Y%m%dT%H%M%S%fZ")
            except ValueError:
                continue
            insert("Historial", "Antes del ajuste · " + stamp.strftime("%d/%m/%Y %H:%M:%S UTC"), path.read_text(encoding="utf-8"))
        if (folder / "analysis/changes.md").is_file():
            insert("Historial", "Motivo de la versión", (folder / "analysis/changes.md").read_text(encoding="utf-8"))
        insert("Historial", f"Versión {graph.version} · Informe actual", (folder / REPORT).read_text(encoding="utf-8"))
        for tree, detail, entries in self.tables.values():
            if entries:
                first = next(iter(entries))
                tree.selection_set(first)
                show_text(detail, entries[first])
        self.tabs.select(0)
        self.tabs.tab(self.feedback_page, state="disabled" if frozen or not (folder / "analysis/copilot-input.json").exists() else "normal")
        self.next_button.configure(text="Volver al resultado" if approved else "Ir a aprobación")
        self.revise_button.pack_forget()
        if frozen:
            self.revise_button.pack(side="right", padx=4)

    def _show_output(self, graph, decision, output):
        self._show(5)
        exists = output.is_file()
        self.result_status.configure(text=f"Versión {graph.version} aprobada por {decision.approver} · "
                                     + (f"BPMN generado\n{output}" if exists else "Lista para generar el BPMN definitivo."))
        for widget in (self.generate_button, self.code_button, self.directory_button):
            widget.pack_forget()
        self.version_button.pack_forget()
        active = self.code_button if exists else self.generate_button
        active.pack(anchor="w", pady=12)
        self.consult.pack(anchor="w", pady=6)
        self.directory_button.pack(anchor="w", pady=6)
        self.version_button.pack(anchor="w", pady=6)
