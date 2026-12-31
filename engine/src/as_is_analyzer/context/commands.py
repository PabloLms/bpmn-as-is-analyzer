"""Local knowledge commands. Approval and publication are intentionally separate."""
from as_is_analyzer.locations import knowledge_dir
import json
from pathlib import Path

from .discovery import discover
from .knowledge import approve, publish, review, stage
from .resolver import build_context


def configure(commands, context, target):
    target.add_argument("--service-id")
    target.add_argument("--flow-id")
    target.add_argument("--artifact-id")
    target.add_argument("--symbol-id")
    target.add_argument("--trace-id")
    target.add_argument("--fragment-id")
    context.add_argument("--relation", choices=["owner", "endpoint"], action="append")
    context.add_argument("--direct-only", action="store_true")
    context.add_argument("--api", help="METHOD /route, qualified by --service-id")
    context.add_argument("--within-flow", help="Restrict a service or API to this flow")
    context.add_argument("--environment", default="local")
    context.add_argument("--revision", type=int)
    context.add_argument("--kind", action="append", default=[])
    context.add_argument("--limit", type=int, default=50)
    context.add_argument("--offset", type=int, default=0)
    context.add_argument("--preview-legacy", action="store_true", help="Explicitly inspect legacy draft documents")

    prepare = commands.add_parser("stage-knowledge", help="Create a private proposal from reviewed inputs")
    sources = prepare.add_mutually_exclusive_group(required=True)
    sources.add_argument("--report", type=Path, help="analyze-interactions JSON")
    sources.add_argument("--fragments", type=Path, help="JSON array of selected fragments")
    prepare.add_argument("--entry-method", help="HTTP method of the verified entry")
    prepare.add_argument("--environment")
    prepare.add_argument("--flow-id")
    prepare.add_argument("--remove", action="append", default=[])
    review_cmd = commands.add_parser("review-knowledge", help="Inspect complete proposed versions and digest")
    approval = commands.add_parser("approve-knowledge", help="Record explicit local approval of reviewed content")
    approval.add_argument("--reviewer", required=True)
    approval.add_argument("--digest", required=True)
    release = commands.add_parser("publish-knowledge", help="Commit an approved proposal to the local index")
    for command in (prepare, review_cmd, approval, release):
        command.add_argument("--knowledge", type=Path, default=knowledge_dir())
        command.add_argument("--proposal", type=Path, required=True)


def execute(args):
    root, path = args.knowledge, args.proposal
    if args.command == "stage-knowledge":
        if args.report:
            if not args.flow_id or not args.entry_method:
                raise ValueError("Provide --flow-id and --entry-method for the report")
            report = json.loads(args.report.read_text(encoding="utf-8"))
            environment = report["environment"]
            if args.environment and args.environment != environment:
                raise ValueError("Environment differs from evidence")
            fragments = discover(report, args.flow_id, args.entry_method)
        else:
            if args.flow_id or args.entry_method:
                raise ValueError("Specify scopes inside the fragment list")
            environment = args.environment or "local"
            fragments = json.loads(args.fragments.read_text(encoding="utf-8"))
        stage(root, path, environment, fragments, remove=args.remove)
        return {"state": "STAGED", "path": str(path)}
    if args.command == "review-knowledge":
        return review(root, path)
    if args.command == "approve-knowledge":
        approve(root, path, args.digest, args.reviewer)
        return {"state": "APPROVED", "digest": args.digest}
    if args.command == "publish-knowledge":
        return publish(root, path)
    raise ValueError("Unknown knowledge command")


def select(args, target):
    if args.direct_only and args.relation:
        raise ValueError("Select either direct matches or named relations")
    if args.within_flow and not args.service_id:
        raise ValueError("--within-flow requires --service-id")
    relations = () if args.direct_only else (args.relation or ("owner", "endpoint"))
    return build_context(args.knowledge, relations=relations, fragment_id=args.fragment_id, environment=args.environment, service=args.service_id or target,
                   api=args.api, flow=args.flow_id or args.within_flow, revision=args.revision,
                   symbol=args.symbol_id, artifact=args.artifact_id, trace=args.trace_id, kinds=args.kind,
                   limit=args.limit, max_chars=args.max_chars, offset=args.offset)


def register_draft(args):
    # Preserve discovery as a private draft. It cannot mutate published content.
    from as_is_analyzer.artifact_catalog.catalog import register_entity
    saved, created = register_entity(args.draft_dir, args.entity_type, args.name, args.description,
                                     args.alias, args.evidence)
    return {"state": "DRAFT", "id": saved.id, "created": created, "version": saved.version}
