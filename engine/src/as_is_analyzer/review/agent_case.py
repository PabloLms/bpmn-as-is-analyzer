"""Local agent-case lifecycle. Only a separate human action can record approval."""
import hashlib
from pathlib import Path

from .approval_v2 import approve_v2, check_review, record_paths, submit_v2, verify_v2
from .refinement import SCOPES, history, initialize, read, request, respond, write
from .modeling import model_case, validate_case

MODEL = "modeling/candidate.toon"
CONTEXT = "analysis/review-inputs.json"
EVIDENCE = "evidence/evidence-index.json"
REPORT = "modeling/review.md"
FILES = ("manifest.json", "analysis/rules.toon", "analysis/knowledge.json", "analysis/context.md", "analysis/findings.toon",
         "analysis/coverage.toon", "analysis/questions.toon", "analysis/technical-artifacts.toon",
         "refinements/requests.toon", REPORT)


def package(root):
    sources = list(FILES)
    if (root / "analysis/scope.json").is_file():
        from .workspace import workspace_files
        sources.extend(workspace_files(root))
    if (root / "project-context.md").is_file():
        sources.append("project-context.md")
    for req, answer in history(root):
        if answer:
            sources.append(f"refinements/results/{req.request}.toon")
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in sources}


def verify_inputs(model, context, evidence):
    root = model.parent.parent
    if (model, context, evidence) != (root / MODEL, root / CONTEXT, root / EVIDENCE):
        raise ValueError("Use the case review paths")
    if read(context) != package(root):
        raise ValueError("Changed review package")
    validate_case(root)


def paths(root, templates):
    return root / MODEL, root / CONTEXT, root / EVIDENCE, templates


def report_case(root, templates):
    inputs = paths(root, templates)
    candidate, counts = validate_case(root)
    if any(path.exists() for path in record_paths(inputs[0])):
        raise ValueError("Review already submitted")
    (root / REPORT).write_text(render_report(root, candidate, counts), encoding="utf-8")
    return candidate, counts


def pending_groups(coverage, facts):
    groups = {}
    for item in coverage:
        if item["disposition"] != "PENDING":
            continue
        uid = item["evidence_id"]
        fact = facts.get(uid, {})
        reason = item.get("reason") or "Pendiente"
        context = fact.get("service", "Alcance general")
        category = fact.get("label") if fact.get("kind") in {"log", "feign_pending", "log_pending"} else "Correlación"
        if fact.get("kind") == "feign_pending":
            category = "Feign · " + fact["label"].split(" · ")[-1]
        elif fact.get("kind") == "log_pending":
            category = ("Java · application_log" if fact.get("label", "").endswith("application_log")
                        else "Revisar · " + fact["label"].split(" · ")[-1])
        elif "Hora " in reason or "hora de exportación" in reason:
            category = "Tiempo"
        elif "ruta Java" in reason:
            category = "Código"
        elif "mensajería" in reason or "Entrega" in reason:
            category = "Mensajería"
        elif "HTTP" in reason:
            category = "HTTP"
        key = category, reason, context
        groups.setdefault(key, []).append(uid)
    for (category, reason, context), ids in groups.items():
        impact = "Técnico" if category in {"Tiempo", "Código"} or "técnica" in reason else "Funcional por confirmar"
        action = {"Tiempo": "Verificar zona y reloj del origen", "Código": "Revisar ruta y perfil Java",
                  "HTTP": "Contrastar solicitud, respuesta y spans", "Mensajería": "Verificar mensaje y consumidor"}.get(
                      category, "Contrastar la evidencia y confirmar el alcance")
        if category == "Java · application_log":
            impact = "Técnico"
            action = "Comprobar alias, perfil y traza de la operación Java"
        if "técnica Feign" in reason:
            action = "Comprobar span, intento e identificador de solicitud"
        yield f"{category} · {reason} · {context} · {len(ids)} hallazgo(s) · {impact} · {action}", ids


def render_report(root, candidate, counts, proposal=None):
    """Render either the saved report or an in-memory proposal preview."""
    coverage = read(root / "analysis/coverage.toon")
    gaps = [item for item in coverage if item["disposition"] == "PENDING"]
    questions = read(root / "analysis/questions.toon")
    report = [f"# Revisión · {candidate.name}", "", f"Cobertura: {candidate.coverage}", "",
              "## Alcance", "Una variante inferida. El orden proyectado depende del perfil y de los supuestos del caso.",
              "La validación automática comprueba estructura y trazabilidad. El responsable decide la fidelidad funcional.",
              "", "## Pendientes para la persona revisora"]
    from html import escape
    facts = {item["id"]: item for item in read(root / "analysis/findings.toon")}
    for title, ids in pending_groups(gaps, facts):
        report.extend(["<details><summary>" + escape(title) + "</summary>", ""])
        for uid in ids:
            fact = facts[uid]
            detail = f"- {uid} · fila {fact.get('line', 'sin fila')}"
            if fact["kind"] == "log_pending":
                detail += f" · SHA-256 {fact.get('source_sha256')} · {escape(fact['label'])}"
            if fact["kind"] == "log_pending" and fact.get("note"):
                detail += " · " + escape(fact["note"])
            if fact["kind"] == "feign_pending":
                detail += f" · SHA-256 {fact.get('source_sha256')} · {fact['note']}"
            report.append(detail)
        report.extend(["", "</details>", ""])
    report.extend(f"- {q['request']} · {q['status']} · {q['question']}" for q in questions)
    report.extend(["", "## Cobertura de hallazgos"])
    report.extend(f"- {key}: {value}" for key, value in sorted(counts.items()))
    linked = [item for item in coverage if facts[item["evidence_id"]]["kind"] in {"context_log", "soap"}]
    if linked:
        report.extend(["", "## Interacciones y evidencias de contexto",
                       "Varias actividades en una fila indican contexto compartido. El resultado funcional requiere confirmación.", ""])
        for item in linked:
            uid = item["evidence_id"]
            fact = facts[uid]
            detail = f"- {escape(fact['label'])} · {', '.join(item['elements']) or 'pendiente'} · "
            detail += f"fila {fact.get('line')} · SHA-256 {fact.get('source_sha256')} · {uid}"
            if fact["kind"] == "context_log" and fact.get("note"):
                detail += " · " + escape(fact["note"])
            report.append(detail)
    report.extend(["", "## Recorrido que se somete a revisión"])
    report.extend(f"- {node.id} · {node.name}" for node in candidate.nodes)
    report.extend(["", "Comprobar los callbacks, el límite externo, la persistencia y los mensajes.",
                   "Revisar candidate.toon, analysis/coverage.toon y analysis/context.md antes de decidir."])
    if (root / "analysis/scope.json").exists():
        from .workspace import append_report
        append_report(root, candidate, report, proposal)
    return "\n".join(report) + "\n"


def review_case(root, templates):
    inputs = paths(root, templates)
    candidate, counts = report_case(root, templates)
    write(root / CONTEXT, package(root))
    submit_v2(*inputs)
    _, digest = check_review(*inputs)
    return {"status": "IN_REVIEW", "coverage": candidate.coverage, "counts": counts,
            "digest": digest, "report": str(root / REPORT)}


def configure(commands):
    group = commands.add_parser("agent-case", help="Local analyst, modeler and reviewer handoffs")
    group.add_argument("--case", required=True, type=Path)
    group.add_argument("--template-dir", type=Path, default=Path("templates/camunda7"))
    actions = group.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init")
    init.add_argument("--index", type=Path, required=True)
    init.add_argument("--flow", required=True)
    init.add_argument("--knowledge", type=Path)
    init.add_argument("--revision", type=int)
    init.add_argument("--environment", default="local")
    ask = actions.add_parser("request")
    ask.add_argument("--requested-by", required=True, choices=["modeler", "reviewer"])
    ask.add_argument("--scope", required=True, choices=sorted(SCOPES))
    ask.add_argument("--question", required=True)
    reply = actions.add_parser("respond")
    reply.add_argument("--request", required=True)
    reply.add_argument("--index", type=Path, required=True)
    reply.add_argument("--status", required=True, choices=["RESOLVED", "PARTIAL", "UNKNOWN"])
    reply.add_argument("--finding", required=True)
    reply.add_argument("--limitations", default="")
    reply.add_argument("--specialist", choices=sorted(SCOPES))
    for cmd in (ask, reply):
        cmd.add_argument("--evidence-id", action="append", required=True)
    actions.add_parser("model")
    actions.add_parser("review")
    approval = actions.add_parser("approve", help="Human decision, never an agent action")
    approval.add_argument("--approver", required=True)
    approval.add_argument("--digest", required=True)
    approval.add_argument("--accept-partial", action="store_true")
    actions.add_parser("verify")


def execute(args):
    root = args.case
    if args.action == "init":
        return initialize(root, args.index, args.knowledge, args.flow, args.environment, args.revision)
    if args.action == "request":
        return request(root, args.requested_by, args.scope, args.question, args.evidence_id)
    if args.action == "respond":
        return respond(root, args.index, args.request, args.status, args.finding, args.evidence_id,
                       args.limitations, args.specialist)
    if args.action == "model":
        return model_case(root)
    if args.action == "review":
        return review_case(root, args.template_dir)
    bundle = paths(root, args.template_dir)
    if args.action == "approve":
        return approve_v2(*bundle, args.approver, review_digest=args.digest,
                          accept_partial=args.accept_partial).model_dump(mode="json")
    return verify_v2(*bundle).model_dump(mode="json")
