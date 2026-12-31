"""Project only scoped technical facts. Raw HAR bodies and log content stay out of agent files."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
import re


def label(value, fallback="desconocido"):
    text = re.sub(r"[^\w./{}#:@ -]", "_", str(value or ""))[:120]
    return text.strip() or fallback


def route(value):
    try:
        path = urlsplit(value or "").path
    except ValueError:
        return "/"
    return "/" + "/".join(label(s) if re.fullmatch(r"[a-zA-Z_{}-]{1,48}", s) else "{id}"
                           for s in path.split("/") if s)


class Findings:
    def __init__(self, scenario):
        self.lanes = {}
        self.rows = [dict(kind="scope", label=scenario, status="INFERRED", order=1)]

    def add(self, kind, title, service, *, group="code", status="INFERRED", node_type="serviceTask", **details):
        key = (group, service)
        row = dict(kind=kind, label=title, service=service, lane=self.lanes.setdefault(key, len(self.lanes)+1),
                   status=status, order=len(self.rows)+1, node_type=node_type)
        row.update({k: v for k, v in details.items() if v is not None and v != ""})
        self.rows.append(row)
        return row

    def gap(self, reason, **ref):
        self.rows.append(dict(kind="gap", label="Pendiente", reason=reason, order=len(self.rows)+1,
                              status="UNKNOWN", **ref))

    @staticmethod
    def link(sender, receiver, protocol):
        sender.update(to_order=receiver["order"], protocol=protocol)


def from_code(findings, payload):
    """Bound a projection by entrypoint and Java call sites. Only follow unique contracts."""
    graphs = {s["service_id"]: s["java_graph"] for s in payload["services"]
              if s.get("source_snapshot_status") == "VERIFIED"}
    routes = {(m["service_id"], m["method_id"]): m for m in payload["route_matches"]}
    if not routes:
        raise ValueError("No se encontró una ruta Java verificable para el método y endpoint seleccionados.")
    interactions = payload["static_interactions"]
    methods, actions, contracts, callbacks = {}, defaultdict(dict), defaultdict(list), defaultdict(list)
    for sid, graph in graphs.items():
        for m in graph["methods"]:
            methods[sid, m["id"]] = m
        for edge in graph["call_edges"]:
            if not edge.get("spring_resolution"):
                actions[sid, edge["source_method"]][edge["site_line"], edge["column"]] = edge
        for item in graph.get("spring_bindings", []):
            actions[sid, item["source_method"]][item["line"], item["column"]] = item
        for site in graph["unresolved_calls"]:
            if site.get("target_name") == "convertAndSend":
                actions[sid, site["source_method"]][site["site_line"], site["column"]] = dict(site, resolution="QUEUE")
    for edge in payload["feign_edges"]:
        contracts[edge["source_service_id"], edge["source_method_id"]].append(edge)
    for site in interactions["callbacks"]:
        callbacks[site["service"], site["source"], site["line"], site["contract"]].append(site)

    visiting = set()
    visited = set()
    queues = interactions["queues"]

    def visit(sid, mid, label_path, parent=None, protocol="HTTP"):
        key = sid, mid
        method = methods.get(key)
        if not method or key in visiting or len(visiting) >= 60 or len(visited) >= 400:
            findings.gap(f"{sid}: destino ausente, recursión o límite de exploración", service=sid)
            return
        if key in visited:
            findings.gap(f"{sid}: llamada repetida a {method['name']}, revisar multiplicidad", service=sid)
            return
        visiting.add(key)
        visited.add(key)
        ref = dict(source=method["source"], line=method["line"])
        if label_path:
            row = findings.add("entry", "Recibir " + label_path, sid, path=label_path, **ref)
            if parent is not None:
                findings.link(parent, row, protocol)
        else:
            findings.add("method", label(method["class"] + "." + method["name"]), sid, **ref)
        for (line, _), call in sorted(actions[key].items()):
            ref = dict(source=call["source"], line=line)
            action = call["resolution"]
            name = label(call["target_name"])
            target_method = call.get("target_method")
            if action == "JPA_PROXY":
                findings.add("jpa", "Persistencia · " + name, sid, operation=name, **ref)
            elif action == "QUEUE":
                pubs = [q for q in queues if q["role"] == "publisher" and q["service"] == sid
                        and q["source"] == ref["source"] and q["line"] == line]
                if len(pubs) != 1 or not pubs[0]["queue"]:
                    findings.gap(f"{sid}: publicación sin cola única", service=sid, **ref)
                    continue
                queue = pubs[0]["queue"]
                sent = findings.add("publish", "Publicar · " + queue, sid, node_type="sendTask",
                                    queue=queue, **ref)
                receivers = [q for q in queues if q["role"] == "listener" and q["queue"] == queue
                             and q["service"] in pubs[0]["peers"] and sid in q["peers"] and q["service"] != sid]
                if len(receivers) == 1:
                    peer = receivers[0]
                    recv = findings.add("async_links", "Consumidor posible · " + queue, peer["service"],
                                        node_type="receiveTask", source=peer["source"], line=peer["line"],
                                        delivery="POSSIBLE", queue=queue, unresolved=True,
                                        reason="Relación por configuración. Falta confirmar la entrega.")
                    findings.link(sent, recv, "AMQP")
                else:
                    findings.gap(f"{sid}: {queue} sin consumidor inequívoco", service=sid, **ref)
            elif action == "FEIGN_PROXY":
                sites = callbacks[sid, ref["source"], line, target_method]
                edges = contracts[sid, target_method]
                if len(sites) == 1 and sites[0].get("resolution") == "MATCHED":
                    site = sites[0]
                    field = label(site["field"])
                    target, dest, path = site["target"], site["target_method"], site["path"]
                    sent = findings.add("callback", "Callback · " + field, sid, field=field,
                                        guard="Se cumple la regla de " + field if site.get("guard") else None,
                                        target=target, path=path, node_type="sendTask", unresolved=True,
                                        reason="Condición del callback sin evaluar: " + field, **ref)
                elif len(edges) == 1 and not sites:
                    edge = edges[0]
                    target, dest, path = edge["target_service_id"], edge["target_method_id"], edge["path"]
                    sent = findings.add("feign", "Invocar · " + route(path), sid, path=route(path),
                                        node_type="sendTask", target=target, **ref)
                else:
                    findings.add("external", "Límite HTTP · " + name, sid, unresolved=True,
                                 reason="Destino remoto sin resolver: " + name, **ref)
                    continue
                visit(target, dest, route(path), sent)
            elif target_method and (sid, target_method) in methods:
                visit(sid, target_method, None)
            else:
                findings.gap(f"{sid}: llamada sin resolver · {name}", service=sid, **ref)
        visiting.remove(key)

    for (sid, mid), match in routes.items():
        visit(sid, mid, match["http_method"] + " " + match["matched_path"])
    if len(routes) != 1:
        findings.gap("Varios puntos de entrada posibles. Acota el servicio o la ruta.")
    findings.gap("Análisis de código: el orden y las condiciones de ejecución requieren confirmación.")


def timestamp(value):
    try:
        instant = datetime.fromisoformat(value)
        return instant.timestamp() if instant.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def auxiliary_links(rows, *, pending=None):
    from ..correlation import pair_events, compatible
    from ..ingestion.dynatrace import TraceRecord

    records = [TraceRecord.model_construct(**dict(row, source_file=row.get("source_file") or "")) for row in rows]
    originals = {id(record): row for record, row in zip(records, rows)}
    pairs, unresolved = pair_events(records, include_details=True)
    if pending is not None:
        for item in unresolved:
            origin = item["origin"]
            pending[origin["source_file"], origin["source_row"], origin["sha256"]] = item["candidates"]
    linked = {}
    servers = defaultdict(list)
    for record in records:
        key = record.service, record.dynatrace_trace_id, record.dynatrace_span_id
        if all(key) and record.event.get("kind") == "http_server_request":
            servers[key].append(record)
    for record, request in pairs:
        if record is not request and record.service and record.service == request.service:
            linked[id(originals[id(record)])] = originals[id(request)]
    for record in records:
        if record.event.get("kind") == "http_server_completion":
            matches = servers[record.service, record.dynatrace_trace_id, record.dynatrace_span_id]
            if len(matches) == 1 and compatible(record, matches[0]):
                linked[id(originals[id(record)])] = originals[id(matches[0])]
    return linked


def technical_context(rows):
    """Resolve support within one trace. Shared context does not assert delivery."""
    soap, servers, messages = defaultdict(list), defaultdict(list), defaultdict(list)

    def span(row, family):
        trace, sid = row.get(family + "_trace_id"), row.get(family + "_span_id")
        if row.get("service") and trace and sid:
            return row["service"], trace, sid
        return None

    def consistent(left, right, fields):
        return all(left.get(k) is None or right.get(k) is None or left[k] == right[k] for k in fields)

    for row in rows:
        event = row["event"]
        native = span(row, "dynatrace")
        app = span(row, "application")
        if event.get("kind") == "soap_exchange" and native:
            soap[native].append(row)
        if event.get("kind") == "http_server_request" and app:
            servers[app].append(row)
        if app and event.get("kind") == "messaging" and event.get("action") in {"consume", "publish"}:
            messages[app, event["action"]].append(row)

    calls, support = set(), {}
    for pair in soap.values():
        if len(pair) != 2:
            continue
        start, end = pair
        if (start["event"].get("direction") == "request" and end["event"].get("direction") == "response"
                and timestamp(start.get("timestamp")) is not None and timestamp(end.get("timestamp")) is not None
                and timestamp(start["timestamp"]) < timestamp(end["timestamp"])
                and consistent(start, end, ("request_id", "attempt", "application_trace_id", "application_span_id"))
                and consistent(start["event"], end["event"], ("operation",))):
            calls.add(id(start))
            support[id(end)] = ([start], "Respuesta SOAP observada, resultado funcional por confirmar")

    categories = {"client_address": "Contexto de cliente", "validation_started": "Inicio de validación",
                  "key_found": "Clave localizada", "async_start": "Inicio asíncrono",
                  "publish_prepare": "Preparación de publicación", "publish_reported": "Publicación reportada"}
    for row in rows:
        event = row["event"]
        kind = event.get("kind")
        diagnostic = event.get("diagnostic")
        app = span(row, "application")
        when = timestamp(row.get("timestamp"))
        if not app or when is None:
            continue
        if kind == "idempotency_header_check" or (kind == "application_log" and diagnostic in {
                "client_address", "validation_started", "key_found"}):
            matches = servers.get(app, [])
            if len(matches) != 1:
                continue
            target = matches[0]
            if diagnostic != "key_found" and (not span(row, "dynatrace") or span(row, "dynatrace") != span(target, "dynatrace")):
                continue
            if diagnostic == "key_found" and (not row.get("thread_name") or row["thread_name"] != target.get("thread_name")):
                continue
            start = timestamp(target.get("timestamp"))
            if start is None or start > when:
                continue
            title = categories.get(diagnostic, "Comprobación de idempotencia")
        elif kind == "application_log" and diagnostic in {"async_start", "publish_prepare", "publish_reported"}:
            matches = messages.get((app, "publish"), [])
            if not span(row, "dynatrace") or any(span(m, "dynatrace") != span(row, "dynatrace") for m in matches):
                continue
            title = categories[diagnostic] + " · contexto de publicación sin asignación individual"
        elif kind == "application_log" and event.get("consumer_context"):
            matches = messages.get((app, "consume"), [])
            title = "Contexto de recepción · procesamiento sin confirmar"
        else:
            continue
        if matches and all(consistent(row, m, ("request_id", "attempt", "dynatrace_trace_id")) for m in matches):
            if len(matches) > 1:
                title += " · contexto compartido"
            support[id(row)] = (matches, title)
    return calls, support


JAVA_LOG_REASONS = {
    "UNRESOLVED_COMPONENT": "Servicio ausente o ambiguo en el catálogo",
    "UNVERIFIED_SOURCE": "Revisión de código sin verificar",
    "UNRESOLVED_PROFILE": "Entorno o perfil Spring sin resolver",
    "MISSING_LOG_METADATA": "Falta logger o mensaje para localizar la sentencia",
    "AMBIGUOUS_SITE": "Varias sentencias Java compatibles",
    "PARTIAL_PARSE": "Análisis Java incompleto, revisar errores de sintaxis",
    "NO_SITE": "Sin sentencia Java compatible en el perfil",
    "OUT_OF_SCOPE": "Sentencia fuera del grafo de operaciones",
    "SITE_ONLY": "Sentencia localizada sin operación observada inequívoca",
    "AMBIGUOUS_OPERATION": "Varias operaciones observadas compatibles",
    "CORRELATED": "Asociación Java pendiente de verificar en esta traza",
}


def java_log_note(site):
    if not site.get("source"):
        reason = JAVA_LOG_REASONS.get(site.get("status"), "Registro sin atribución funcional")
        if "candidate_count" in site:
            reason += f" · {site['candidate_count']} coincidencias en {site['environment']}"
        return reason
    profiles = ", ".join(site["profiles"]) or "default"
    return (f"Java · {site['service_id']} · {site['owner']}#{site['method']} · {site['source']}:{site['line']} · "
            f"{site['environment']} · perfiles {profiles} ({site['profile_source']}) · "
            f"huella {site['fingerprint']}")


def from_telemetry(findings, payload):
    """Treat each trace independently. Never infer delivery from proximity or queue alone."""
    aliases = {item["component"].casefold(): item["service_id"] for item in payload["observed_components"]}
    groups = defaultdict(list)
    for trace in payload["dynatrace_traces"]:
        for record in trace["records"]:
            trace_id = record.get("trace_id") or record.get("dynatrace_trace_id")
            groups[trace_id or ("unlinked", len(groups))].append(record)
    # The runner correlates by application trace ID. Require a unique operation as well.
    http = defaultdict(list)
    har = defaultdict(list)
    for trace in payload["dynatrace_traces"]:
        for row in trace["records"]:
            event = row["event"]
            if event.get("kind") == "http_server_request" and row.get("trace_id") and event.get("route"):
                http[row["trace_id"], event.get("http_method"), route(event["route"])].append(row)
    for item in payload["har_exchanges"]:
        har[item.get("trace_id"), item["method"], route(item["safe_url"])].append(item)
    browser_links = {}
    for (key, verb, path), exchanges in har.items():
        matches = http.get((key, verb, path), [])
        unique = bool(key and len(matches) == len(exchanges) == 1)
        for item in exchanges:
            client = findings.add("har", "Cliente HAR · " + label(verb) + " " + path, "Cliente HAR",
                                  group=("har", item["source_row"]), status="OBSERVED", node_type="sendTask",
                                  line=item["source_row"], source="HAR", unresolved=not unique,
                                  reason=None if unique else "HAR sin operación única por traceId, método y ruta")
            if unique:
                browser_links[id(matches[0])] = client
    for ordinal, (group, rows) in enumerate(groups.items(), 1):
        rows.sort(key=lambda r: (timestamp(r.get("timestamp")) is None, timestamp(r.get("timestamp")) or 0,
                                 r.get("source_sha256") or "", r.get("source_row") or 0))
        parents, spans, messages = defaultdict(list), defaultdict(list), defaultdict(list)
        for row in rows:
            event = row["event"]
            trace, span = row.get("dynatrace_trace_id"), row.get("dynatrace_span_id")
            if trace and span:
                spans[trace, span, event.get("kind")].append(row)
            if trace and row.get("dynatrace_parent_span_id") and event.get("kind") == "http_server_request":
                parents[trace, row["dynatrace_parent_span_id"]].append(row)
            if trace and event.get("kind") == "messaging" and event.get("queue") and event.get("message_id"):
                messages[trace, event["queue"], event["message_id"]].append(row)
        tasks = {}
        links = []
        soap_calls, context = technical_context(rows)
        entries = {(r.get("source_sha256"), r.get("source_row")): r for r in rows
                   if r["event"].get("kind") in {"http_server_request", "feign_request"} and r.get("source_sha256")}
        for record in rows:
            site = record["event"].get("java_log")
            if not site:
                continue
            if site["status"] in {"AMBIGUOUS_SITE", "AMBIGUOUS_OPERATION", "UNVERIFIED_SOURCE", "UNRESOLVED_PROFILE",
                                  "PARTIAL_PARSE", "SITE_ONLY", "OUT_OF_SCOPE"}:
                context.pop(id(record), None)
            if site["status"] == "CORRELATED":
                target = entries.get((site["target_sha256"], site["target_row"]))
                if target is not None and target["event"]["kind"] == site["operation_kind"]:
                    operation = "Feign" if site["operation_kind"] == "feign_request" else "HTTP"
                    context[id(record)] = ([target], f"Contexto {operation} · sentencia Java correlacionada")
        pending_feign = {}
        auxiliary = auxiliary_links(rows, pending=pending_feign)
        answered = {id(auxiliary[id(r)]) for r in rows
                    if r["event"].get("kind") == "feign_response" and id(r) in auxiliary}
        for row in sorted(rows, key=lambda item: id(item) in auxiliary or id(item) in context):
            event = row["event"]
            kind = event.get("kind")
            raw = (row.get("service") or "").casefold()
            service = aliases.get(raw) or label(raw, "Sin servicio")
            ref = dict(source_sha256=row.get("source_sha256"), line=row.get("source_row"), source="Dynatrace")
            when = timestamp(row.get("timestamp"))
            common = dict(group=group, status="OBSERVED", trace_group=ordinal, **ref)
            site = event.get("java_log")
            if site:
                common["note"] = java_log_note(site)
            if not aliases.get(raw):
                findings.gap(f"Componente sin resolver en el catálogo: {service}", service=service, **ref)
            if when is None:
                findings.gap("Hora ausente o sin zona verificable", service=service, **ref)
            if row.get("timestamp_conflict"):
                findings.gap("Discrepancia entre hora de exportación y evento UTC", service=service, **ref)
            if not isinstance(group, str):
                findings.gap("Sin traza identificable", service=service, **ref)
            if kind == "idempotency_header_check" and event.get("header_present") is False:
                findings.gap("Cabecera de idempotencia ausente · verificar efecto sobre el flujo", service=service, **ref)
            if id(row) in context:
                targets, title = context[id(row)]
                orders = [tasks[id(target)]["order"] for target in targets]
                findings.rows.append(dict(kind="context_log", label=title, service=service,
                                          order=len(findings.rows)+1, support_orders=orders, **common))
                continue
            if id(row) in auxiliary:
                response = kind == "feign_response"
                title = "Respuesta HTTP · " + str(event.get("http_status") or "sin estado") if response else "Evidencia auxiliar · " + label(kind)
                findings.rows.append(dict(kind="response" if response else "auxiliary", label=title,
                                          service=service, order=len(findings.rows)+1,
                                          support_order=tasks[id(auxiliary[id(row)])]["order"], **common))
                continue
            if id(row) in soap_calls:
                task = findings.add("soap", "Invocar servicio SOAP", service, **common)
            elif kind in {"application_log", "soap_exchange", "structured_payload_omitted", "idempotency_header_check"}:
                reason = {"application_log": "Registro sin atribución funcional",
                          "soap_exchange": "SOAP sin pareja inequívoca",
                          "structured_payload_omitted": "Contenido estructurado sin asociación verificable",
                          "idempotency_header_check": "Comprobación de idempotencia sin solicitud única"}[kind]
                if site:
                    reason = JAVA_LOG_REASONS[site["status"]]
                findings.rows.append(dict(kind="log_pending", label="Evidencia pendiente · " + label(kind),
                                          order=len(findings.rows)+1, service=service, reason=reason, **common))
                continue
            elif kind in {"http_server_request", "feign_request"}:
                path = route(event.get("route"))
                verb = label(event.get("http_method"))
                outgoing = kind == "feign_request"
                task = findings.add("feign" if outgoing else "entry", ("Solicitar " if outgoing else "Recibir ") +
                                    verb + " " + path, service, path=path, verb=verb,
                                    node_type="sendTask" if outgoing else "serviceTask", **common)
                if not outgoing:
                    matches = [m for m in payload.get("route_matches", []) if m["service_id"] == service
                               and m["observation_source"] == "dynatrace_server_log" and
                               (m["observation_source_row"], m["observation_source_file"]) ==
                               (row.get("source_row"), row.get("source_file"))]
                    if len(matches) == 1:
                        match = matches[0]
                        findings.add("method", "Código asociado · " + label(match["method_name"]), service,
                                     status="CODE_CONFIRMED", group=group, source=match["source"], line=match["line"],
                                     support_order=task["order"])
                    elif service in aliases.values():
                        findings.gap(f"{service}: falta ruta Java única para {path}", service=service, **ref)
                if outgoing:
                    trace, span = row.get("dynatrace_trace_id"), row.get("dynatrace_span_id")
                    peers = parents.get((trace, span), [])
                    if (len(peers) == len(spans[trace, span, kind]) == 1
                            and peers[0]["event"].get("route") == event.get("route") and event.get("route")
                            and peers[0]["event"].get("http_method") == event.get("http_method") and event.get("http_method")):
                        links.append((task, peers[0], "HTTP"))
                    else:
                        findings.gap("HTTP sin servidor correlacionado de forma única", service=service, **ref)
                    if id(row) not in answered:
                        findings.gap("Respuesta HTTP sin confirmar", service=service, **ref)
            elif kind == "messaging":
                queue = label(event.get("queue"))
                if event.get("action") not in {"publish", "consume"}:
                    findings.add("log", "Mensajería · " + queue, service, unresolved=True,
                                 reason="Acción de mensajería no clasificada", **common)
                    continue
                sent = event.get("action") == "publish"
                task = findings.add("publish" if sent else "async_links",
                                    ("Publicar · " if sent else "Recibir · ") + queue, service, queue=queue,
                                    node_type="sendTask" if sent else "receiveTask", **common)
                pair = messages[row.get("dynatrace_trace_id"), event.get("queue"), event.get("message_id")]
                if len(pair) == 2 and event.get("action") in {"publish", "consume"}:
                    publisher, receipt = pair
                    parent = publisher.get("dynatrace_span_id")
                    received_at = timestamp(receipt.get("timestamp"))
                    published_at = timestamp(publisher.get("timestamp"))
                    if (publisher["event"].get("action") == "publish" and receipt["event"].get("action") == "consume"
                            and parent and receipt.get("dynatrace_parent_span_id") == parent
                            and receipt.get("dynatrace_span_id") and received_at and published_at and received_at > published_at):
                        if sent:
                            links.append((task, receipt, "AMQP"))
                        else:
                            task["delivery"] = "OBSERVED"
                    else:
                        findings.gap("Entrega ambigua o sin relación de spans", service=service, **ref)
                else:
                    findings.gap("Falta la pareja de mensajería inequívoca", service=service, **ref)
            elif kind == "sql_operation":
                tables = event.get("tables") or []
                table = label(tables[0]) if len(tables) == 1 else None
                task = findings.add("jpa", "SQL · " + label(event.get("sql_operation")) + (" · " + table if table else ""),
                                    service, table=table, **common)
            elif kind == "feign_response":
                findings.gap("Respuesta HTTP sin solicitud inequívoca", service=service, **ref)
                task = findings.add("response", "Respuesta HTTP · " + str(event.get("http_status") or "sin estado"), service, **common)
            else:
                if kind in {"feign_detail", "feign_body_end"}:
                    key = (row.get("source_file") or "", row.get("source_row"), row.get("source_sha256"))
                    candidates = pending_feign.get(key, [])
                    reason = "Evidencia técnica Feign sin solicitud compatible"
                    if candidates:
                        reason = "Evidencia técnica Feign con correlación ambigua"
                    elif key not in pending_feign:
                        reason = "Evidencia técnica Feign sin servicio verificable"
                    references = [f"{ref['sha256']} · fila {ref['source_row']}" for ref in candidates]
                    findings.rows.append(dict(kind="feign_pending", label="Detalle técnico · " + label(kind),
                                              order=len(findings.rows)+1, service=service, reason=reason,
                                              note="Solicitudes candidatas: " + (", ".join(references) or "ninguna"),
                                              **common))
                    continue
                reason = ("Evidencia técnica sin interacción inequívoca" if kind in {"feign_body", "http_server_completion"}
                          else "Registro sin atribución funcional")
                task = findings.add("log", "Registro · " + label(kind, "sin clasificar"), service,
                                    unresolved=True, reason=reason, **common)
            tasks[id(row)] = task
        lanes = defaultdict(list)
        for task in tasks.values():
            lanes[task["lane"]].append(task)
        for activities in lanes.values():
            if len(activities) > 1:
                findings.gap("Causalidad de la secuencia sin confirmar", service=activities[0]["service"], trace_group=ordinal)
        for row in rows:
            if id(row) in browser_links:
                findings.link(browser_links[id(row)], tasks[id(row)], "HAR / HTTP")
        for sender, receiver, protocol in links:
            peer = tasks[id(receiver)]
            if sender["lane"] != peer["lane"]:
                findings.link(sender, peer, protocol)
            else:
                findings.gap("Interacción interna sin cruce de participantes", service=peer["service"])
    if not groups:
        findings.gap("Sin registros Dynatrace para el alcance seleccionado")
    if len(groups) > 1:
        findings.gap("Varias trazas separadas: no se presupone continuidad entre ellas")


def project_findings(request, payload):
    findings = Findings(request.mode.value)
    if request.endpoint:
        # Only the explicit entrypoint starts the static traversal.
        matches = [row for row in payload["route_matches"] if row.get("observation_source") is None]
        if matches:
            from_code(findings, dict(payload, route_matches=matches))
        else:
            findings.add("entry", "Ruta solicitada · " + request.http_method + " " + route(request.endpoint),
                         "Entrada sin resolver", status="UNKNOWN", unresolved=True,
                         reason="Sin método Java único para la ruta seleccionada")
    else:
        from_telemetry(findings, payload)
    if len(findings.rows) > 1 and all(row["kind"] in {"gap", "feign_pending", "log_pending"} for row in findings.rows[1:]):
        findings.add("log", "Sin operaciones atribuibles", "Sin resolver", status="UNKNOWN", unresolved=True,
                     reason="Revisar la calidad de las entradas")
    if len(findings.rows) == 1:
        raise ValueError("No se encontró evidencia. Revisa el endpoint o los archivos de entrada.")
    return findings.rows
