from __future__ import annotations

import json
import re
from collections.abc import Iterator
from urllib.parse import urlparse

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError

from as_is_analyzer.utils.redaction import redact_sensitive_text


HTTP_METHODS = "GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
FEIGN_PREFIX = re.compile(r"^\[([^\]#]+)#([^\]]+)\]\s*(.*)$", re.DOTALL)
FEIGN_REQUEST = re.compile(rf"^--->\s+({HTTP_METHODS})\s+(\S+)\s+HTTP/[\d.]+", re.IGNORECASE)
FEIGN_RESPONSE = re.compile(r"^<---\s+HTTP/[\d.]+\s+(\d{3})(?:\s+\((\d+)ms\))?", re.IGNORECASE)
FEIGN_BODY_END = re.compile(r"(?:--->|<---)\s*END HTTP\s*\((\d+)-byte body\)", re.IGNORECASE)
SERVER_REQUEST = re.compile(rf"^({HTTP_METHODS})\s+'([^']+)'\s*,\s*parameters=", re.IGNORECASE)
HTTP_COMPLETE = re.compile(r"^Completed\s+(\d{3})\s+([A-Za-z]+)", re.IGNORECASE)
SQL_START = re.compile(r"^\s*(select|insert|update|delete|merge|call|with)\b", re.IGNORECASE)
SQL_TABLE = re.compile(r"\b(?:from|join|update|into|delete\s+from)\s+([A-Za-z_][\w.$]*)", re.IGNORECASE)
SQL_ALIAS = re.compile(r"^[A-Z]{1,4}\d+_\d+$", re.IGNORECASE)
SQL_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")
DYNAMIC_PATH = re.compile(r"^(?:\d{4,}|[0-9a-fA-F]{16,}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{20,})$")
INLINE_SENSITIVE = re.compile(
    r"(?i)(['\"]?(?:authorization|password|passwd|pinBlock|accountNumber|documentNumber|"
    r"businessDocumentNumber|interactiveBusinessCard|certificateId|imei|imsi|phoneNumber|"
    r"email|clientIp|ipAddress|privateIp|access[_-]?token|refresh[_-]?token|"
    r"xDigital|digitalSignature|signature|hmac|propagation-data)['\"]?"
    r"\s*[:=]\s*)(['\"]?)([^,'\"}\s]+)"
)


def _sql_structure(raw: str) -> dict:
    operation = SQL_START.match(raw)
    if not operation or operation.group(1).casefold() == "call" or len(raw) > 100_000:
        return {"status": "UNSUPPORTED"}
    try:
        statements = sqlglot.parse(raw, error_level=ErrorLevel.RAISE, error_message_context=0)
    except (SqlglotError, RecursionError, ValueError):
        return {"status": "PARSE_FAILED"}
    if len(statements) != 1 or not isinstance(statements[0], (
        exp.Select, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Union, exp.Intersect, exp.Except,
    )):
        return {"status": "UNSUPPORTED"}
    statement = statements[0]
    if statement.find(exp.Command):
        return {"status": "UNSUPPORTED"}

    def columns(expression: exp.Expression) -> list[str]:
        result = set()
        for column in expression.find_all(exp.Column):
            name, table = column.name, column.table
            identifiers = (column.this, column.args.get("table"))
            if any(isinstance(item, exp.Identifier) and item.args.get("quoted") for item in identifiers):
                continue
            if SQL_IDENTIFIER.fullmatch(name) and (not table or SQL_IDENTIFIER.fullmatch(table)):
                result.add(f"{table}.{name}" if table else name)
        return sorted(result)

    filters = list(statement.find_all(exp.Where))
    operators = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Like, exp.Between, exp.Is, exp.And, exp.Or, exp.Not)
    return {
        "status": "PARSED",
        "columns": columns(statement),
        "filter_columns": sorted({column for item in filters for column in columns(item)}),
        "filter_operators": sorted({type(node).__name__.upper() for item in filters for node in item.walk() if isinstance(node, operators)}),
        "join_count": len(list(statement.find_all(exp.Join))),
        "has_group_by": bool(statement.find(exp.Group)),
        "has_order_by": bool(statement.find(exp.Order)),
    }


def _safe_route(raw: str) -> tuple[str | None, str]:
    parsed = urlparse(raw)
    host = parsed.hostname
    path = parsed.path if parsed.scheme else raw.split("?", 1)[0]
    parts = []
    for part in path.split("/"):
        parts.append("{id}" if DYNAMIC_PATH.fullmatch(part) else part)
    return host, "/".join(parts) or "/"


def _field_shapes(value, prefix: str = "") -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    def walk(item, path: str) -> Iterator[dict[str, str]]:
        if isinstance(item, dict):
            for key, child in item.items():
                yield from walk(child, f"{path}.{key}" if path else str(key))
        elif isinstance(item, list):
            if item:
                yield from walk(item[0], f"{path}[]")
            else:
                yield {"path": f"{path}[]", "type": "unknown"}
        else:
            kind = "null" if item is None else "boolean" if isinstance(item, bool) else "number" if isinstance(item, (int, float)) else "string"
            yield {"path": path, "type": kind}
    for item in walk(value, prefix):
        found.append(item)
    return found


def _body_values(value, prefix: str = "") -> list[dict[str, object]]:
    found: list[dict[str, object]] = []

    def walk(item, path: str):
        if isinstance(item, dict):
            for key, child in item.items():
                child_path = f"{path}.{key}" if path else str(key)
                walk(child, child_path)
        elif isinstance(item, list):
            for child in item:
                walk(child, f"{path}[]")
        elif isinstance(item, str):
            candidate = item.strip()
            if candidate.startswith(("{", "[")):
                try:
                    nested = json.loads(candidate)
                except json.JSONDecodeError:
                    nested = None
                if isinstance(nested, (dict, list)):
                    walk(nested, path)
                    return
            found.append({"path": path, "value": item})
        elif item is None or isinstance(item, (bool, int, float)):
            found.append({"path": path, "value": item})

    walk(value, prefix)
    return found


def _restore_script_escapes(text: str) -> str:
    def repair(match: re.Match) -> str:
        slashes, following = match.group(1), match.group(2)
        if following in ("'", "n") and (following == "'" or len(slashes) >= 2):
            return "\\" * len(slashes) + following
        if len(slashes) >= 4:
            return "\\" * (len(slashes) - 1) + "/" + following
        return match.group(0)
    text = re.sub(r"(/+)(['n])", repair, text)
    text = re.sub(r"(/{4,})([^'/])", repair, text)
    return text.replace("'", '"')


def _parse_inline_body(text: str, include_values: bool) -> tuple[list[dict[str, str]], str, list[dict[str, object]], object | None]:
    start = min((position for position in (text.find("{"), text.find("[")) if position >= 0), default=-1)
    if start < 0:
        return [], "not_present", [], None
    candidate = text[start:].strip()
    candidate, _ = re.subn(r"/'(<masked-[^>]+>)'([A-Za-z_][A-Za-z0-9_]*)/':", r"\1/',/'\2/':", candidate)
    parsed = None
    for candidate_text in (candidate, _restore_script_escapes(candidate)):
        try:
            parsed = json.loads(candidate_text)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(parsed, (dict, list)):
        return [], "unparsed", [], None
    # Some loggers serialize nested objects as strings. Inspect one level regardless of DTO name.
    if isinstance(parsed, dict):
        for key, value in parsed.items():
            if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
                for encoded in (value, _restore_script_escapes(value)):
                    try:
                        nested = json.loads(encoded)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(nested, (dict, list)):
                        parsed[key] = nested
                    break
    values, original = (_body_values(parsed), parsed) if include_values else ([], None)
    return _field_shapes(parsed), "parsed_shape_only", values, original


def analyze_log_message(
    message: str | None,
    logger_name: str | None = None,
    capture_safe_body_values: bool = False,
) -> dict:
    """Extract structure. Only use full value capture with synthetic laboratory input."""
    raw = message or ""
    logger = logger_name or ""
    low = (logger + " " + raw).casefold()
    event: dict[str, object] = {"kind": "application_log", "evidence_status": "OBSERVED"}

    feign = FEIGN_PREFIX.match(raw)
    if feign:
        client, method, tail = feign.groups()
        event.update({"client": client, "method": method})
        request = FEIGN_REQUEST.match(tail)
        response = FEIGN_RESPONSE.match(tail)
        body_end = FEIGN_BODY_END.search(tail)
        if request:
            host, route = _safe_route(request.group(2))
            event.update({"kind": "feign_request", "http_method": request.group(1).upper(), "host": host, "route": route})
            event["summary"] = f"Feign request {request.group(1).upper()} {route}"
            return event
        if response:
            event.update({"kind": "feign_response", "http_status": int(response.group(1)), "duration_ms": int(response.group(2)) if response.group(2) else None})
            event["summary"] = f"Feign response HTTP {response.group(1)}"
            return event
        if body_end:
            byte_count = int(body_end.group(1))
            event.update({"kind": "feign_body_end", "direction": "request" if body_end.group(0).startswith("--->") else "response", "body_bytes": byte_count, "body_present": byte_count > 0})
            event["summary"] = f"Feign body marker; {byte_count} bytes"
            return event
        body_fields, parse_status, body_values, body_payload = _parse_inline_body(tail, capture_safe_body_values)
        if body_fields or parse_status != "not_present":
            event.update({"kind": "feign_body", "direction": "request_or_response", "body_present": True, "body_fields": body_fields, "body_parse_status": parse_status})
            if capture_safe_body_values:
                event["body_observed_values"] = body_values
                if body_payload is not None:
                    event["body_observed_payload"] = body_payload
            if capture_safe_body_values:
                event["summary"] = f"Feign body shape extracted ({len(body_fields)} fields; synthetic values retained locally)"
            else:
                event["summary"] = f"Feign body shape extracted ({len(body_fields)} fields; values omitted)"
            return event
        event["kind"] = "feign_detail"
        event["summary"] = "Feign metadata observed; header/body values omitted"
        return event

    server = SERVER_REQUEST.match(raw)
    if server:
        host, route = _safe_route(server.group(2))
        event.update({"kind": "http_server_request", "http_method": server.group(1).upper(), "host": host, "route": route})
        event["summary"] = f"Incoming HTTP {server.group(1).upper()} {route}"
        return event

    completed = HTTP_COMPLETE.match(raw)
    if completed:
        event.update({"kind": "http_server_completion", "http_status": int(completed.group(1)), "result": completed.group(2).upper()})
        event["summary"] = f"HTTP server completed with {completed.group(1)}"
        return event

    if "hibernate.sql" in logger.casefold() or re.search(r"\b(?:jdbc|jdbctemplate|jdbcclient)\b", logger, re.I):
        operation = SQL_START.match(raw)
        names = {name.upper() for name in SQL_TABLE.findall(raw)}
        aliases = sorted(name for name in names if SQL_ALIAS.fullmatch(name))
        tables = sorted(names - set(aliases))
        event.update({
            "kind": "sql_operation",
            "sql_operation": operation.group(1).upper() if operation else "UNKNOWN",
            "tables": tables,
            "sql_aliases": aliases,
            "sql_structure": _sql_structure(raw),
        })
        event["summary"] = f"SQL {event['sql_operation']} operation; {len(tables)} explicit table references"
        return event

    if "idempotency" in low or "x-idempotency-key" in low:
        missing = bool(re.search(r"\b(?:not present|missing|absent)\b", raw, re.I))
        event.update({"kind": "idempotency_header_check", "header_present": not missing})
        event["summary"] = "Idempotency header missing" if missing else "Idempotency header check observed"
        return event

    if any(token in low for token in ("soapaction", "soap-env:envelope", "webservicelogger", "handleRequest".casefold(), "handleResponse".casefold())):
        action = re.search(r"SOAPAction:\s*['\"]?([^\s'\"]+)", raw, re.I)
        direction = re.search(r"\bhandle(request|response)\b", raw, re.I)
        event.update({"kind": "soap_exchange", "operation": action.group(1) if action else None,
                      "direction": direction.group(1).lower() if direction else None})
        event["summary"] = "SOAP request/response observed; XML values omitted"
        return event

    if any(token in low for token in ("jms", "servicebus", "service bus", "messagebus", "buslistener", "publisher", "queue", "topic")):
        action = "publish" if any(token in low for token in ("publish", "sent", "send", "publisher")) else "consume" if any(token in low for token in ("received", "consume", "listener", "receiver")) else "message"
        event.update({"kind": "messaging", "action": action, "logger": logger})
        envelope = re.fullmatch(r"(?:publish|received) queue ([a-z0-9._-]{1,128}) messageId=([A-Za-z0-9_-]{1,128})", raw)
        if envelope:
            event.update(queue=envelope.group(1), message_id=envelope.group(2))
        event["summary"] = f"Messaging {action} observed; destination requires code/config confirmation"
        return event

    if ("{" in raw and ":" in raw) or raw.lstrip().startswith("[{"):
        event.update({"kind": "structured_payload_omitted", "payload_present": True})
        event["summary"] = "Structured application payload omitted; values require explicit schema extraction"
        return event

    # Keep only the diagnostic category, never the logged argument.
    for pattern, category in (
        (r"client[ _-]?ip\s*:", "client_address"),
        (r"validating\s+[\w.-]+\s*:", "validation_started"),
        (r"key found (?:correctly|successfully)\b", "key_found"),
        (r"start the asynchronous process\b", "async_start"),
        (r"publishing raw json payload\s*:", "publish_prepare"),
        (r"published successfully\b", "publish_reported"),
    ):
        if re.match(pattern, raw.strip(), re.I):
            event["diagnostic"] = category
            break
    if re.search(r"consumer|listener|receiver", logger, re.I):
        event["consumer_context"] = True
    safe = redact_sensitive_text(raw)
    safe = INLINE_SENSITIVE.sub(r"\1\2[REDACTED]", safe)
    safe = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[REDACTED_IP]", safe)
    safe = re.sub(r"\b\d{6,}\b", "[REDACTED_NUMBER]", safe)
    if len(safe) > 120:
        event["summary"] = f"Application log message omitted ({len(safe)} chars; logger {logger or 'unknown'})"
    else:
        event["summary"] = safe or f"Application log event ({logger or 'unknown'})"
    return event