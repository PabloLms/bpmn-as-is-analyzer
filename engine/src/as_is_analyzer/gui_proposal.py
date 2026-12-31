"""Local review of a coordinator response. No case file changes until Apply."""
import tkinter as tk
from tkinter import ttk, messagebox

from .gui_flow import show_text, text_panel, dark_mode
from .review.comparison import Comparison, CONFLICT, INVALID, PARTIAL, SUPPORTED
from .review.agent_case import REPORT
from .review.workspace import PROPOSAL


class ProposalDialog(tk.Toplevel):
    def __init__(self, window, folder, templates):
        super().__init__(window.root)
        self.window = window
        self.folder = folder
        self.templates = templates
        self.title("Comparar propuesta · Copilot")
        self.geometry(f"{min(1170, self.winfo_screenwidth()-50)}x{min(760, self.winfo_screenheight()-95)}")
        self.minsize(850, 500)
        self.transient(window.root)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.caption = ttk.Label(self, text=folder.name, padding=12, font=("Segoe UI Semibold", -20))
        self.caption.grid(row=0, column=0, sticky="ew")
        self.page = ttk.Frame(self, padding=14)
        self.page.grid(row=1, column=0, sticky="nsew")
        self.entry_page()
        self.grab_set()

    def clear(self):
        for child in self.page.winfo_children():
            child.destroy()

    def entry_page(self, initial=""):
        self.clear()
        self.caption.configure(text=self.folder.name)
        ttk.Label(self.page, text="Pega el JSON del coordinador para contrastarlo con las evidencias locales.",
                  wraplength=740).pack(anchor="w", pady=(0, 10))
        footer = ttk.Frame(self.page)
        footer.pack(side="bottom", fill="x", pady=8)
        ttk.Button(footer, text="Comparar propuesta", command=self.load, bootstyle="primary").pack(side="right")
        self.raw = tk.Text(self.page, wrap="word", width=50, height=12, undo=True, font=self.window.reading_font)
        scroll = ttk.Scrollbar(self.page, command=self.raw.yview)
        scroll.pack(side="right", fill="y")
        self.raw.configure(yscrollcommand=scroll.set)
        self.raw.pack(fill="both", expand=True)
        self.raw.insert("1.0", initial)
        self.raw.focus_set()
        if (self.folder / PROPOSAL).is_file():
            ttk.Button(footer, text="Revisar selección guardada", command=self.load_saved).pack(side="left")

    def load_saved(self):
        self.raw.delete("1.0", "end")
        self.raw.insert("1.0", (self.folder / PROPOSAL).read_text(encoding="utf-8"))
        self.load()

    def load(self):
        self.source = self.raw.get("1.0", "end").strip()
        try:
            self.review = Comparison(self.folder, self.source)
        except Exception as error:
            messagebox.showerror("No se pudo comparar", str(error)[:800], parent=self)
            return
        self.comparison_page()

    def comparison_page(self):
        self.clear()
        saved = self.review.existing == self.review.proposal
        mode = "Selección guardada · Revisión local" if saved else "Nueva propuesta · Comparación con el borrador"
        self.caption.configure(text=mode)
        header = ttk.Frame(self.page)
        header.pack(fill="x")
        ttk.Button(header, text="Volver al JSON", command=lambda: self.entry_page(self.source)).pack(side="right")
        self.summary = ttk.Label(header, bootstyle="primary", wraplength=680)
        self.summary.pack(side="left")
        footer = ttk.Frame(self.page)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        self.forward = ttk.Button(footer, text="Vista previa", command=self.preview, bootstyle="primary")
        self.forward.pack(side="right")
        self.accept = ttk.Button(footer, text="Aceptar", command=lambda: self.choose("Aceptar"))
        self.accept.pack(side="left")
        self.edit = ttk.Button(footer, text="Editar…", command=self.edit_item)
        self.edit.pack(side="left", padx=8)
        ttk.Button(footer, text="Descartar", command=lambda: self.choose("Descartar")).pack(side="left")
        ttk.Button(footer, text="Restablecer", command=lambda: self.choose("Sin decidir")).pack(side="left", padx=8)
        self.hint = ttk.Label(self.page, wraplength=820, text="Solo se aplican las filas aceptadas o editadas. "
                              "La comparación local destaca conflictos concretos; revisa también las interpretaciones.")
        self.hint.pack(anchor="w", pady=9)
        if self.review.existing:
            self.hint.configure(text="✓ Ya está en el borrador. Para conservar una fila, selecciónala también. "
                                     "Al aplicar se sustituye la selección anterior y se guarda en Historial.")
        tabs = ttk.Notebook(self.page)
        tabs.pack(fill="both", expand=True)
        findings = ttk.Frame(tabs, padding=(0, 8))
        gaps = ttk.Frame(tabs)
        tabs.add(findings, text="Cambios y resúmenes")
        tabs.add(gaps, text=f"Pendientes del analizador ({len(self.review.gaps)})")
        show_text(text_panel(gaps), "Estos puntos permanecen aunque descartes la propuesta.\n\n" +
                  ("\n\n".join(self.review.gaps) or "Sin vacíos registrados en la cobertura original."))
        findings.columnconfigure(0, weight=5, uniform="columns")
        findings.columnconfigure(1, weight=6, uniform="columns")
        findings.rowconfigure(0, weight=1)
        left = ttk.Frame(findings)
        right = ttk.Frame(findings)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right.grid(row=0, column=1, sticky="nsew")
        self.tree = ttk.Treeview(left, columns=("what", "result", "decision"), show="headings", selectmode="browse")
        for field, name, width in (("what","Propuesta",138),("result","Contraste",155),("decision","Decisión",110)):
            self.tree.heading(field, text=name)
            self.tree.column(field, width=width, minwidth=76)
        danger, ok, warning = ("#ffaca5", "#70e2b0", "#ffd17c") if dark_mode(self.window.root) else (
            "#b42318", "#187447", "#945c02")
        for color, tag in ((danger, CONFLICT), (danger, INVALID), (ok, SUPPORTED), (warning, PARTIAL)):
            self.tree.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(left, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.side_by_side = ttk.Frame(right)
        self.side_by_side.columnconfigure((0, 1), weight=1, uniform="compare")
        self.side_by_side.rowconfigure(0, weight=1)
        self.compare_panels = []
        for i, title in enumerate(("Borrador actual", "Propuesta")):
            frame = ttk.Labelframe(self.side_by_side, text=title, padding=4)
            frame.grid(row=0, column=i, sticky="nsew", padx=3)
            panel = text_panel(frame)
            panel.configure(height=4, width=10, font=self.window.reading_font)
            self.compare_panels.append(panel)
        self.sources = ttk.Frame(right)
        self.sources.pack(fill="both", expand=True)
        self.detail = text_panel(self.sources)
        self.detail.configure(font=self.window.reading_font)
        self.tree.bind("<<TreeviewSelect>>", self.inspect)
        tabs.bind("<<NotebookTabChanged>>", lambda _: footer.pack_forget() if tabs.index("current") else
                  footer.pack(side="bottom", before=self.hint, fill="x", pady=(12, 0)))
        self.refresh()
        first = next((r.key for r in self.review.items.values() if r.status in (CONFLICT, INVALID)), next(iter(self.review.items)))
        self.tree.selection_set(first)
        self.tree.see(first)
        self.inspect()

    def key(self):
        return self.tree.selection()[0]

    def inspect(self, event=None):
        if not self.tree.selection():
            return
        item = self.review.items[self.key()]
        original = self.review.original_text[item.key]
        self.accept.configure(state="disabled" if original.status in (INVALID, CONFLICT) or item.decision == "Editado" else "normal")
        self.edit.configure(state="disabled" if original.status == INVALID else "normal")
        blocks = [f"{item.title}   ·   {item.status}"]
        self.side_by_side.pack_forget()
        if item.unchanged:
            blocks.append("Ya está en el borrador · Sin cambios\n" + item.text)
        elif item.current and item.current != item.text:
            self.side_by_side.pack(before=self.sources, fill="x", pady=(0, 8))
            show_text(self.compare_panels[0], item.current)
            show_text(self.compare_panels[1], item.text)
        elif item.current == item.text:
            blocks.append("Mismo texto · Solo cambia el estado\n" + item.text)
        else:
            blocks.append("Propuesta nueva\n" + item.text)
        if item.decision == "Editado" and original.text not in (item.current, item.text):
            blocks.append("Antes de tu corrección\n" + original.text)
        if item.key.startswith("note:"):
            target = "Pendiente" if item.pending else "Nota"
            if item.current_pending is not None and item.current_pending != item.pending:
                previous = "Pendiente" if item.current_pending else "Nota"
                blocks.append(f"Estado: {previous} → {target}")
            else:
                blocks.append("Estado: " + target)
        blocks.append("Contraste y evidencias\n" + item.evidence)
        show_text(self.detail, "\n\n".join(blocks))

    def refresh(self):
        choices = list(self.review.items.values())
        for item in choices:
            title = ("✓  " if item.unchanged else "") + item.title
            update = dict(values=(title, item.status, item.decision), tags=(item.status,))
            if self.tree.exists(item.key):
                self.tree.item(item.key, **update)
            else:
                self.tree.insert("", "end", iid=item.key, **update)
        conflicts = sum(item.status == CONFLICT for item in choices)
        selected = sum(item.decision in ("Aceptar", "Editado") for item in choices)
        unchanged = sum(item.unchanged for item in choices)
        self.summary.configure(text=f"{selected}/{len(choices)} seleccionados   ·   {conflicts} contradicciones   ·   "
                                    f"{unchanged} sin cambios")
        self.forward.configure(state="normal" if selected else "disabled")
        self.inspect()

    def choose(self, action):
        if not self.tree.selection():
            return
        self.review.decide(self.key(), action)
        self.refresh()

    def edit_item(self):
        if not self.tree.selection():
            return
        key = self.key()
        item = self.review.items[key]
        popup = tk.Toplevel(self)
        popup.transient(self)
        popup.title("Editar · " + item.title)
        editor = tk.Text(popup, width=64, height=9, wrap="word", font=self.window.reading_font)
        editor.pack(fill="both", expand=True, padx=14, pady=12)
        editor.insert("1.0", item.text)
        pending = tk.BooleanVar(popup, value=item.pending)
        if key.startswith("note:"):
            ttk.Checkbutton(popup, text="Mantener como pendiente", variable=pending).pack(anchor="w", padx=14)

        def save():
            try:
                self.review.decide(key, "Editar", editor.get("1.0", "end"), pending.get())
            except ValueError as error:
                messagebox.showerror("Comprueba la corrección", str(error)[:420], parent=popup)
                return
            popup.destroy()
            self.grab_set()
            self.refresh()

        popup.protocol("WM_DELETE_WINDOW", lambda: (popup.destroy(), self.grab_set()))
        ttk.Button(popup, text="Guardar corrección", command=save).pack(pady=10)
        popup.grab_set()

    def preview(self):
        try:
            _, graph, report = self.review.preview()
        except Exception as error:
            messagebox.showerror("Revisa la selección", str(error)[:650], parent=self)
            return
        popup = tk.Toplevel(self)
        popup.transient(self)
        popup.title("Vista previa · Informe resultante")
        popup.geometry(f"{min(960, self.winfo_width())}x{min(720, self.winfo_height())}")
        popup.minsize(690, 510)
        footer = ttk.Frame(popup, padding=10)
        footer.pack(side="bottom", fill="x")

        def back():
            popup.destroy()
            self.grab_set()

        def apply():
            try:
                if self.window._case_path() != self.folder:
                    raise ValueError("El caso activo cambió. Compara la propuesta otra vez.")
                self.review.apply(self.templates)
            except Exception as error:
                messagebox.showerror("No se pudo aplicar", str(error)[:650], parent=popup)
                return
            popup.destroy()
            self.destroy()
            self.window._agent_review()

        popup.protocol("WM_DELETE_WINDOW", back)
        ttk.Button(footer, text="Volver a comparar", command=back).pack(side="left")
        ttk.Button(footer, text="Aplicar selección", command=apply, bootstyle="primary").pack(side="right")
        tabs = ttk.Notebook(popup)
        tabs.pack(fill="both", expand=True)
        changes, output, original = (ttk.Frame(tabs) for _ in range(3))
        for page, label in ((changes,"Resumen"), (output,"Informe resultante"), (original,"Informe actual")):
            tabs.add(page, text=label)
        show_text(text_panel(changes), self.review.summary(graph))
        show_text(text_panel(output), report)
        show_text(text_panel(original), (self.folder / REPORT).read_text(encoding="utf-8"))
        popup.grab_set()
