"""Project only technical references from an analyzed transfer into reviewable fragments."""
from pathlib import PurePosixPath

from .knowledge import Fragment, normalize_api


def source_ref(source, line):
    path = PurePosixPath(source.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or ":" in source or line < 1:
        raise ValueError("Expected a relative evidence path and positive line")
    return f"{path}:{line}"


def discover(report, flow, entry_method):
    result = {}
    scenario = report["transfer_flow"]
    steps = scenario["steps"]
    if not steps or steps[0]["kind"] != "entry":
        raise ValueError("Expected a resolved transfer entry")
    evidence = source_ref(steps[0]["source"], steps[0]["line"])
    result[f"flow:{flow}"] = Fragment(id=f"flow:{flow}", kind="flow", flow=flow,
        title=flow, content=f"{scenario['entry']} · {scenario['status']}", references=(evidence,),
        evidence_status="INFERRED")
    routes = {(e["target_service_id"], e["path"]): e["http_method"] for e in report["feign_edges"]}
    routes.update({(e["target"], e["path"]): e["http_method"] for e in report["callbacks"]
                   if e.get("target") and e.get("path")})
    services = {s["service"] for s in steps}
    for service in sorted(services):
        if service not in report["spring"]:
            raise ValueError("Unrecognized service")
        result[f"service:{service}"] = Fragment(id=f"service:{service}", kind="service", service=service,
            title=service, content="Spring · " + (", ".join(report["spring"][service]["profiles"] or []) or "default"),
            references=(f"catalog:{service}",), evidence_status="CODE_CONFIRMED")
    guards = {site["field"]: site.get("guard") for site in report["callbacks"]}
    current = {}
    for i, step in enumerate(steps):
        service, kind = step["service"], step["kind"]
        ref = source_ref(step["source"], step["line"])
        if kind in ("entry", "feign", "callback"):
            recipient = service if kind == "entry" else step["target"]
            method = entry_method if kind == "entry" else routes.get((recipient, step["path"]))
            if not method or recipient not in services:
                raise ValueError("Unresolved API scope")
            endpoint = normalize_api(f"{method} {step['path']}")
            current[recipient] = endpoint
            api_id = f"api:{recipient}:{endpoint}"
            target = steps[i+1] if i+1 < len(steps) and steps[i+1]["service"] == recipient else None
            if not target:
                raise ValueError("Missing controller evidence")
            controller = target.get("method", "").split("::")[-1].split("(")[0]
            result[api_id] = Fragment(id=api_id, kind="api", service=recipient, api=endpoint,
                                      title=endpoint, content=f"{recipient} · {endpoint} · {controller}", symbol=controller or None,
                                      references=(source_ref(target["source"], target["line"]),),
                                      evidence_status="CODE_CONFIRMED")
        symbol = step.get("method", "").split("::")[-1].split("(")[0] or None
        artifact = step.get("table") or step.get("queue")
        fields = ("target", "path", "field", "operation", "table", "queue", "selection")
        description = " · ".join(str(step[key]) for key in fields if step.get(key))
        if kind == "callback" and guards.get(step["field"]):
            description += " · " + guards[step["field"]]
        key = f"step:{flow}:{step['order']:05}"
        result[key] = Fragment(id=key, kind=kind, service=service, flow=flow, api=current.get(service),
                               title=f"{step['order']} · {kind}", content=description or symbol or ref,
                               references=(ref,), evidence_status="INFERRED", symbol=symbol, artifact=artifact)
    return list(result.values())
