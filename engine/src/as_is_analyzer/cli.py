from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import logging
import sys
import uuid
from pathlib import Path

from pydantic import ValidationError

from as_is_analyzer.locations import cases_dir, knowledge_dir, project_dir
from as_is_analyzer.context import commands as knowledge_commands
from as_is_analyzer.bpmn.generator import generate_bpmn
from as_is_analyzer.bpmn.generator_v2 import generate_bpmn_v2
from as_is_analyzer.code_analysis.java import analyze_target
from as_is_analyzer.context.resolver import build_context
from as_is_analyzer.discovery.registry import AnalyzerRegistry
from as_is_analyzer.ingestion.dynatrace import correlate, read_dynatrace
from as_is_analyzer.models.process import ProcessModel
from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.review.approval_v2 import approve_v2, check_review, record_paths, submit_v2, verify_v2
from as_is_analyzer.review.approval import (
    approve_model,
    publish_approved_model,
    submit_for_review,
    verify_approval,
)
from as_is_analyzer.toon.codec import load_process_model, read_model_payload, serialize_evidence

LOG = logging.getLogger("as_is_analyzer")


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _candidate_model_path(case_id: str) -> Path:
    case_dir = cases_dir() / case_id
    legacy = Path("data/work") / case_id
    if not case_dir.exists() and legacy.is_dir():
        case_dir = legacy
    return candidate_in(case_dir)


def candidate_in(case_dir: Path) -> Path:
    toon_candidate = case_dir / "candidate.toon"
    json_candidate = case_dir / "candidate.json"
    if toon_candidate.is_file():
        return toon_candidate
    if json_candidate.is_file():
        return json_candidate
    return toon_candidate


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="as-is-analyzer", description="Evidence-first AS-IS analysis")
    parser.add_argument("--verbose", action="store_true", help="Enable diagnostic logging")
    commands = parser.add_subparsers(dest="command", required=True)
    from importlib.util import find_spec
    has_demo = find_spec("as_is_analyzer.pilot") is not None
    if has_demo:
        from as_is_analyzer import pilot
        pilot.configure(commands)
    from as_is_analyzer.review.agent_case import configure
    configure(commands)
    from as_is_analyzer.evidence_store import SCOPES

    index = commands.add_parser("index-evidence", help="Index an interaction or normalized trace report")
    index.add_argument("--input", type=Path, required=True)
    index.add_argument("--index", type=Path, required=True)
    index.add_argument("--revision")

    query = commands.add_parser("query-evidence", help="Export an ordered TOON page")
    query.add_argument("--index", type=Path, required=True)
    query.add_argument("--id")
    for scope in SCOPES:
        query.add_argument("--" + scope)
    query.add_argument("--limit", type=int, default=50)
    query.add_argument("--max-chars", type=int, default=24000)
    query.add_argument("--offset", type=int, default=0)
    query.add_argument("--snapshot")
    query.add_argument("--output", type=Path, required=True)

    interactions = commands.add_parser("analyze-interactions", help="Static Feign, callback and RabbitMQ analysis")
    interactions.add_argument("--catalog", type=Path, required=True)
    interactions.add_argument("--environment", required=True)
    if has_demo:
        pilot.configure_interactions(interactions)
    interactions.add_argument("--output", type=Path, required=True)

    dynatrace = commands.add_parser("prepare-dynatrace", help="Normalize exported Dynatrace CSV/JSON")
    dynatrace.add_argument("--input", type=Path, required=True, help="CSV/JSON file or directory")
    dynatrace.add_argument("--output", type=Path, default=cases_dir() / "dynatrace")
    dynatrace.add_argument("--format", choices=("auto", "toon", "json"), default="auto")
    dynatrace.add_argument("--max-message-chars", type=int, default=1000)

    code = commands.add_parser("analyze-code", help="Statically inspect one source target")
    code.add_argument("--profile", action="append", help="Active Spring profile, repeat for several")
    code.add_argument("--target", type=Path, required=True)
    code.add_argument("--analysis-id")
    code.add_argument("--output", type=Path)

    context = commands.add_parser("build-context", help="Select relevant local knowledge documents")
    context_target = context.add_mutually_exclusive_group(required=True)
    context_target.add_argument("--target")
    context_target.add_argument("--analysis-id")
    knowledge_commands.configure(commands, context, context_target)
    context.add_argument("--knowledge", type=Path, default=knowledge_dir())
    context.add_argument("--max-chars", type=int, default=20_000)
    context.add_argument("--output", type=Path, default=cases_dir() / "context-pack.json")

    validate = commands.add_parser("validate-model", help="Validate a candidate ProcessModel")
    validate_target = validate.add_mutually_exclusive_group(required=True)
    validate_target.add_argument("--case-dir", type=Path)
    validate_target.add_argument("--model", type=Path)
    validate_target.add_argument("--analysis-id", "--case-id", dest="analysis_id")

    submit = commands.add_parser("submit-model", help="Mark a human-reviewed candidate IN_REVIEW")
    submit_target = submit.add_mutually_exclusive_group(required=True)
    submit_target.add_argument("--case-dir", type=Path)
    submit_target.add_argument("--model", type=Path)
    submit_target.add_argument("--analysis-id", "--case-id", dest="analysis_id")

    approve = commands.add_parser("approve-model", help="Record explicit human approval")
    approve_target = approve.add_mutually_exclusive_group(required=True)
    approve_target.add_argument("--case-dir", type=Path)
    approve_target.add_argument("--model", type=Path)
    approve_target.add_argument("--analysis-id", "--case-id", dest="analysis_id")
    approve.add_argument("--approver", required=True)
    approve.add_argument("--flow", help="Flow slug in the permanent knowledge base")

    for command in (validate, submit, approve):
        command.add_argument("--context", type=Path, help="Semantic context for v2 review")
        command.add_argument("--evidence", type=Path, help="Evidence bundle for v2 review")
        command.add_argument("--template-dir", type=Path, default=Path("templates/camunda7"))
    validate.add_argument("--require-approved", action="store_true")

    bpmn = commands.add_parser("generate-bpmn", help="Generate BPMN from an approved flow model")
    bpmn.add_argument("--case-dir", type=Path)
    bpmn.add_argument("--flow", required=True, help="Flow slug or path to a JSON or TOON model")
    bpmn.add_argument("--context", type=Path, help="Approved v2 semantic context")
    bpmn.add_argument("--evidence", type=Path, help="Approved v2 evidence bundle")
    bpmn.add_argument("--version", type=int, required=True)
    bpmn.add_argument("--knowledge", type=Path, default=knowledge_dir() / "flows")
    bpmn.add_argument("--output-dir", type=Path, default=project_dir() / "bpmn")
    bpmn.add_argument("--template-dir", type=Path, default=Path("templates/camunda7"))

    schema = commands.add_parser("export-schema", help="Write the current Pydantic JSON Schema")
    schema.add_argument("--output", type=Path)
    schema.add_argument("--schema-version", type=int, choices=(1, 2), default=1)

    entity = commands.add_parser("register-entity", help="Add or update an entity in the local knowledge base")
    entity.add_argument("--type", required=True, dest="entity_type")
    entity.add_argument("--name", required=True)
    entity.add_argument("--description")
    entity.add_argument("--alias", action="append", default=[])
    entity.add_argument("--evidence", action="append", default=[])
    entity.add_argument("--draft-dir", type=Path, default=cases_dir() / "catalog-drafts")
    return parser


def run(args: argparse.Namespace) -> int:
    if getattr(args, "case_dir", None):
        case = args.case_dir.expanduser().resolve(strict=True)
        if not case.is_dir():
            raise ValueError("Expected a case directory")
        if args.command == "generate-bpmn":
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.flow):
                raise ValueError("Expected a flow slug")
            args.knowledge = case / "flows"
            args.output_dir = case / "bpmn"
        else:
            args.model = candidate_in(case)
    if args.command == "run-pilot":
        from as_is_analyzer.pilot import execute
        execute(args)
    elif args.command == "agent-case":
        from as_is_analyzer.review.agent_case import execute
        print(json.dumps(execute(args), ensure_ascii=False, indent=2))
    elif args.command == "index-evidence":
        from as_is_analyzer.evidence_store import build_index

        print(build_index(read_model_payload(args.input), args.index, args.revision))
    elif args.command == "query-evidence":
        from as_is_analyzer.evidence_store import SCOPES, query

        if args.index.resolve() == args.output.resolve():
            raise ValueError("Output must differ from the index")
        filters = {key: getattr(args, key) for key in SCOPES if getattr(args, key) is not None}
        package = query(args.index, evidence_id=args.id, limit=args.limit, max_chars=args.max_chars,
                        offset=args.offset, snapshot=args.snapshot, **filters)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(package.encode())
    elif args.command == "analyze-interactions":
        from as_is_analyzer.interaction_analysis import analyze_catalog
        from as_is_analyzer.microservice_catalog import load_catalog

        catalog = load_catalog(args.catalog)
        if getattr(args, "request", None):
            from as_is_analyzer.pilot import analyze_request
            report = analyze_request(catalog, args)
        else:
            report = analyze_catalog(catalog, args.environment)
        _write_json(args.output, report)
    elif args.command == "prepare-dynatrace":
        if args.max_message_chars < 1:
            raise ValueError("--max-message-chars must be positive")
        paths = [args.input] if args.input.is_file() else sorted(
            path for path in args.input.rglob("*") if path.suffix.lower() in {".csv", ".json"}
        )
        if not paths or any(path.suffix.lower() not in {".csv", ".json"} for path in paths):
            raise ValueError("Input must contain at least one .csv or .json file")
        from as_is_analyzer.correlation import correlation_report
        from as_is_analyzer.ingestion.dynatrace import correlate_feign_exchanges

        rows = read_dynatrace(paths)
        groups = correlate(rows)
        report = correlation_report(rows, correlate_feign_exchanges(rows))
        payload = {
            "traces": [
                {
                    "trace_id": trace_id,
                    "record_count": len(records),
                    "record_kind_counts": dict(Counter(record.record_kind for record in records)),
                    "span_count": len({record.span_id for record in records if record.span_id}),
                    "records": [record.evidence_payload(args.max_message_chars) for record in records],
                }
                for trace_id, records in groups.items()
            ]
        }
        selected_format, serialized, sizes = serialize_evidence(payload, args.format)
        output = args.output.with_suffix(f".{selected_format}")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.with_suffix(".correlation-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        output.write_text(serialized + ("\n" if selected_format == "json" else ""), encoding="utf-8")
        print(
            f"Prepared {sum(len(items) for items in groups.values())} records in {len(groups)} trace groups; "
            f"selected {selected_format} ({sizes[selected_format]} bytes; "
            f"JSON {sizes['json']} bytes, TOON {sizes['toon']} bytes): {output}"
        )
    elif args.command == "analyze-code":
        registry = AnalyzerRegistry(Path(__file__).resolve().parents[3] / "knowledge/index/capabilities.yaml")
        analysis = analyze_target(args.target, semantic=True, profiles=args.profile)
        analysis_id = args.analysis_id or uuid.uuid4().hex[:12]
        analysis["analysis_id"] = analysis_id
        registry.register("java_spring_rest", lambda _: analysis["controllers"], status="PARTIAL")
        registry.register("java_call_graph", lambda _: analysis["java_graph"], status="PARTIAL")
        registry.register("http_clients", lambda _: analysis["http_client_references"], status="PARTIAL")
        registry.register("build_dependencies", lambda _: analysis["build_files"], status="PARTIAL")
        analysis["registered_findings"] = registry.analyze(
            args.target, selected=["java_spring_rest", "java_call_graph", "http_clients", "build_dependencies"]
        )["results"]
        output = args.output or cases_dir() / analysis_id / "analysis.json"
        _write_json(output, analysis)
        print(f"Analysis ID: {analysis_id}; static analysis written to {output}")
    elif args.command in {"stage-knowledge", "review-knowledge", "approve-knowledge", "publish-knowledge"}:
        print(json.dumps(knowledge_commands.execute(args), indent=2, ensure_ascii=False))
    elif args.command == "build-context":
        target = args.target
        if args.analysis_id:
            analysis_path = cases_dir() / args.analysis_id / "analysis.json"
            analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
            target = str(analysis.get("service_id") or analysis.get("target") or "")
            if not target:
                raise ValueError(f"Analysis {args.analysis_id!r} has no target identifier")
        if args.preview_legacy:
            if not target:
                raise ValueError("Legacy preview requires a target")
            context = build_context(args.knowledge, target, args.max_chars, preview_legacy=True)
        else:
            context = knowledge_commands.select(args, target)
        if args.analysis_id:
            context["analysis_id"] = args.analysis_id
        _write_json(args.output, context)
        print(f"Context pack written to {args.output}")
    elif args.command == "validate-model":
        model_path = args.model or _candidate_model_path(args.analysis_id)
        payload = read_model_payload(model_path)
        if payload.get("schema_version") == 2:
            graph = ProcessModelV2.model_validate(payload)
            state = "DRAFT"
            review_path, approval_path = record_paths(model_path)
            if args.require_approved or approval_path.exists():
                state = verify_v2(model_path, args.context, args.evidence, args.template_dir).status
            elif review_path.exists():
                state = check_review(model_path, args.context, args.evidence, args.template_dir)[0].status
            print(f"Valid {state} v2 graph: {graph.id} ({len(graph.nodes)} nodes, {graph.coverage})")
            return 0
        model = ProcessModel.model_validate(payload)
        if args.require_approved or model.status.value == "APPROVED":
            verify_approval(model)
        print(f"Valid {model.status.value} model: {model.id} ({len(model.activities)} activities)")
    elif args.command == "submit-model":
        model_path = args.model or _candidate_model_path(args.analysis_id)
        if read_model_payload(model_path).get("schema_version") == 2:
            review = submit_v2(model_path, args.context, args.evidence, args.template_dir)
            print(f"Submitted v2 model {review.snapshot.model_id} for review")
            return 0
        model = submit_for_review(model_path)
        print(f"Submitted model {model.id} for review")
    elif args.command == "approve-model":
        model_path = args.model or _candidate_model_path(args.analysis_id)
        if read_model_payload(model_path).get("schema_version") == 2:
            if args.flow:
                raise ValueError("Publishing v2 flows is not supported")
            approve_v2(model_path, args.context, args.evidence, args.template_dir, args.approver)
            print(f"External approval recorded at {record_paths(model_path)[1]}")
            return 0
        model = approve_model(model_path, args.approver)
        model_format = model_path.suffix.casefold().lstrip(".")
        published = publish_approved_model(
            model,
            knowledge_dir(),
            args.flow,
            model_format=model_format if model_format in {"json", "toon"} else "json",
        )
        if model_path.name in {"candidate.toon", "candidate.json"}:
            publish_approved_model(model, model_path.parent, published.parent.name, published.suffix.lstrip("."))
        print(f"Approved model {model.id}; content hash recorded at {published}")
    elif args.command == "generate-bpmn":
        flow = Path(args.flow)
        if not args.case_dir and flow.is_file():
            model_path = flow
        else:
            flow_dir = args.knowledge / args.flow
            model_path = next((
                candidate for candidate in (flow_dir / "approved-model.toon", flow_dir / "approved-model.json")
                if candidate.is_file()
            ), flow_dir / "approved-model.json")
        slug = flow.stem if not args.case_dir and flow.is_file() else flow.name
        output = args.output_dir / slug / f"v{args.version}.bpmn"
        if args.case_dir and output.exists():
            raise ValueError(f"BPMN already exists: {output}")
        if read_model_payload(model_path).get("schema_version") == 2:
            generate_bpmn_v2(model_path, output, args.context, args.evidence, args.template_dir,
                             version=args.version)
        else:
            model = load_process_model(model_path)
            if model.version != args.version:
                raise ValueError(f"Requested version {args.version} does not match model version {model.version}")
            if args.case_dir:
                verify_approval(model)
                candidate = load_process_model(candidate_in(case))
                verify_approval(candidate)
                if model.id != candidate.id or model.approval != candidate.approval:
                    raise ValueError("Approved model does not match the case")
            generate_bpmn(model, output, args.template_dir)
        print(f"BPMN written to {output}")
    elif args.command == "export-schema":
        contract = ProcessModelV2 if args.schema_version == 2 else ProcessModel
        suffix = "-v2" if args.schema_version == 2 else ""
        output = args.output or Path(f"schemas/process-model{suffix}.schema.json")
        _write_json(output, contract.model_json_schema())
        print(f"JSON Schema written to {output}")
    elif args.command == "register-entity":
        print(json.dumps(knowledge_commands.register_draft(args)))
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    try:
        return run(args)
    except (OSError, ValueError, ValidationError, RuntimeError) as exc:
        LOG.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())