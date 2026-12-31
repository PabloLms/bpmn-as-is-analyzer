"""Compile case findings into a collaboration. Never use sequence flows across pools."""

from ..models.process_v2 import ProcessModelV2


def project_graph(manifest, facts, questions):
    pending = {uid for request, result in questions if not result or result.status != "RESOLVED"
               for uid in request.evidence_ids}
    pools, nodes, sequences, messages, evidence, ledger, notes = [], [], [], [], [], [], []
    last, starts, tasks, nodes_by_id = {}, {}, {}, {}
    branches = {}

    def node(pool, kind, name, ref):
        uid = f"N{len(nodes)+1}"
        nodes.append(dict(id=uid, participant_id=pool, name=name, type=kind, evidence_ids=[ref]))
        nodes_by_id[uid] = nodes[-1]
        return uid

    def connect(a, b, ref, **kwargs):
        sequences.append(dict(id=f"S{len(sequences)+1}", source_id=a, target_id=b, evidence_ids=[ref], **kwargs))

    def explain(target, reason, ref):
        notes.append(dict(id=f"Note{len(notes)+1}", node_id=target, text=reason, evidence_ids=[ref]))

    triggers, order_ids = {}, {}
    incoming = {f["to_order"] for f in facts.values() if "to_order" in f}
    for uid, f in facts.items():
        kind = f["kind"]
        order_ids[f["order"]] = uid
        origin = f["origin"]
        if f.get("source"):
            origin += " · " + f["source"] + ":" + str(f.get("line", 0))
        if f.get("source_sha256"):
            origin += " · sha256=" + f["source_sha256"]
        evidence.append(dict(id=uid, source=origin, status=f["status"]))
        reason = f.get("reason") or f["label"]
        elements = []
        if kind == "scope":
            state = "GROUPED"
        elif f.get("support_order") or f.get("support_orders"):
            for order in f.get("support_orders") or [f["support_order"]]:
                activity = tasks[order]
                nodes_by_id[activity]["evidence_ids"].append(uid)
                elements.append(activity)
            state = "GROUPED"
        elif kind in {"gap", "feign_pending", "log_pending"}:
            state = "PENDING"
        else:
            lane = f["lane"]
            pool = f"Pool{lane}"
            if lane not in last:
                pools.append(dict(id=pool, name=f["service"]))
                starts[lane] = node(pool, "messageStart" if f["order"] in incoming else "start",
                                    "Inicio · " + f["service"], uid)
                last[lane] = starts[lane]
                if f["order"] in incoming:
                    triggers[f["order"]] = starts[lane]
            previous = last[lane]
            if f.get("guard"):
                split = node(pool, "exclusiveGateway", "¿Aplica " + f["guard"] + "?", uid)
                connect(previous, split, uid)
                branches[lane] = split
                previous = split
            task = node(pool, f["node_type"], f["label"], uid)
            tasks[f["order"]] = task
            connect(previous, task, uid, **({"condition": f["guard"]} if f.get("guard") else {}))
            last[lane] = task
            if lane in branches:
                split = branches.pop(lane)
                join = node(pool, "exclusiveGateway", "Continuar", uid)
                connect(split, join, uid, default=True)
                connect(task, join, uid)
                last[lane] = join
            if f.get("note"):
                explain(task, f["note"], uid)
            state = "REPRESENTED"
            elements.append(task)
        if uid in pending or f.get("unresolved"):
            state, elements = "PENDING", []
            reason = f.get("reason") or "Hallazgo con limitaciones pendientes"
        ledger.append(dict(evidence_id=uid, disposition=state, elements=elements, reason=reason))

    for uid, f in facts.items():
        if "to_order" in f:
            messages.append(dict(id=f"Msg{len(messages)+1}", source_id=tasks[f["order"]],
                                 target_id=triggers.get(f["to_order"], tasks[f["to_order"]]), protocol=f["protocol"],
                                 evidence_ids=[uid, order_ids[f["to_order"]]]))
    summary = next(iter(facts))
    ledger[0]["elements"] = list(starts.values())
    for item in nodes:
        if item["id"] in starts.values():
            item["evidence_ids"].append(summary)
    if not last:
        raise ValueError("No hay actividades sustentadas. Comprueba las trazas o el endpoint seleccionado.")
    for lane, tail in last.items():
        end = node(f"Pool{lane}", "end", "Fin del alcance", summary)
        connect(tail, end, summary)
    state = "PARTIAL" if any(row["disposition"] == "PENDING" for row in ledger) else "COMPLETE"
    model = ProcessModelV2(schema_version=2, version=manifest.get("model_version", 1), id="case7_" + manifest["flow"], name=manifest["flow"],
        description="AS-IS · " + manifest["environment"] + " · " + facts[summary]["label"],
        participants=pools, nodes=nodes, sequence_flows=sequences, message_flows=messages, evidence=evidence,
        annotations=notes, coverage=state)
    return model, ledger
