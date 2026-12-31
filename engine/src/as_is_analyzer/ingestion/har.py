from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlparse

from pydantic import BaseModel, ConfigDict


TRACE_HEADER_NAMES = {"traceid", "x-trace-id", "x-b3-traceid", "dt-trace-id", "x-dynatrace"}
TRACEPARENT = re.compile(r"^[\da-f]{2}-([\da-f]{32})-([\da-f]{16})-[\da-f]{2}$", re.IGNORECASE)
UUID_SEGMENT = re.compile(r"^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$", re.IGNORECASE)
LONG_ID_SEGMENT = re.compile(r"^(?:\d{6,}|[\da-f]{20,})$", re.IGNORECASE)


class HarExchange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file: str
    source_row: int
    trace_id: str | None = None
    span_id: str | None = None
    started_at: str | None = None
    duration_ms: float | None = None
    method: str
    safe_url: str
    url_host: str | None = None
    query_parameter_names: list[str]
    request_mime_type: str | None = None
    request_body_fields: list[dict[str, str]]
    request_body_bytes: int
    response_status: int | None = None
    response_status_text: str | None = None
    response_mime_type: str | None = None
    response_body_fields: list[dict[str, str]]
    response_body_bytes: int


def _safe_url(raw_url: str) -> tuple[str, str | None, list[str]]:
    parsed = urlparse(raw_url)
    safe_segments = []
    for segment in parsed.path.split("/"):
        decoded = unquote(segment)
        if UUID_SEGMENT.fullmatch(decoded) or LONG_ID_SEGMENT.fullmatch(decoded):
            safe_segments.append("{id}")
        else:
            safe_segments.append(segment)
    safe_path = "/".join(safe_segments)
    safe_url = f"{parsed.scheme}://{parsed.netloc}{safe_path}" if parsed.netloc else safe_path
    query_names = list(dict.fromkeys(key for key, _ in parse_qsl(parsed.query, keep_blank_values=True)))
    return safe_url, parsed.hostname, query_names


def _body_fields(value: Any, prefix: str = "", limit: int = 200) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            fields.extend(_body_fields(child, path, limit - len(fields)))
            if len(fields) >= limit:
                break
    elif isinstance(value, list):
        if value:
            fields.extend(_body_fields(value[0], f"{prefix}[]", limit))
        else:
            fields.append({"path": f"{prefix}[]", "type": "unknown"})
    else:
        kind = "null" if value is None else "boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "string"
        fields.append({"path": prefix, "type": kind})
    return fields[:limit]


def _content_shape(content: dict[str, Any] | None) -> tuple[str | None, list[dict[str, str]], int]:
    if not content:
        return None, [], 0
    text = content.get("text")
    mime_type = content.get("mimeType")
    size = content.get("size")
    if not isinstance(size, int):
        size = len(text.encode("utf-8")) if isinstance(text, str) else 0
    if isinstance(text, str):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parameters = parse_qsl(text, keep_blank_values=True) if "=" in text else []
            fields = [{"path": key, "type": "string"} for key in dict.fromkeys(k for k, _ in parameters)]
        else:
            fields = _body_fields(parsed)
    else:
        fields = []
    return mime_type, fields, size


def _header_values(headers: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    trace_id = span_id = None
    for header in headers:
        name = str(header.get("name", "")).casefold()
        value = str(header.get("value", "")).strip()
        if name in TRACE_HEADER_NAMES and value:
            trace_id = value
        elif name == "traceparent":
            match = TRACEPARENT.fullmatch(value)
            if match:
                trace_id, span_id = match.groups()
    return trace_id, span_id


def _body_trace_values(content: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if not content or not isinstance(content.get("text"), str):
        return None, None
    try:
        body = json.loads(content["text"])
    except json.JSONDecodeError:
        return None, None
    trace_id = span_id = None
    pending = [body]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            for key, value in current.items():
                normalized = str(key).casefold().replace("_", "")
                if normalized in {"traceid", "dt.traceid"} and trace_id is None and isinstance(value, str):
                    trace_id = value
                elif normalized in {"spanid", "dt.spanid"} and span_id is None and isinstance(value, str):
                    span_id = value
                elif isinstance(value, (dict, list)):
                    pending.append(value)
        elif isinstance(current, list):
            pending.extend(current)
        if trace_id and span_id:
            break
    return trace_id, span_id


def read_har(path: Path) -> list[HarExchange]:
    """Read HAR request/response metadata and payload shapes, omitting all payload values."""
    har_path = path.expanduser().resolve()
    data = json.loads(har_path.read_text(encoding="utf-8"))
    entries = data.get("log", {}).get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("HAR file must contain log.entries as an array")
    exchanges = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        request = entry.get("request") or {}
        response = entry.get("response") or {}
        request_headers = request.get("headers") or []
        response_headers = response.get("headers") or []
        trace_id, span_id = _header_values([*request_headers, *response_headers])
        request_trace, request_span = _body_trace_values(request.get("postData"))
        response_content = response.get("content")
        response_trace, response_span = _body_trace_values(response_content)
        trace_id = trace_id or request_trace or response_trace
        span_id = span_id or request_span or response_span
        safe_url, host, query_names = _safe_url(str(request.get("url", "")))
        request_mime, request_fields, request_size = _content_shape(request.get("postData"))
        response_mime, response_fields, response_size = _content_shape(response_content)
        try:
            duration = float(entry.get("time")) if entry.get("time") is not None else None
        except (TypeError, ValueError):
            duration = None
        exchanges.append(HarExchange(
            source_file=har_path.as_posix(),
            source_row=index,
            trace_id=trace_id,
            span_id=span_id,
            started_at=entry.get("startedDateTime"),
            duration_ms=duration,
            method=str(request.get("method", "UNKNOWN")).upper(),
            safe_url=safe_url,
            url_host=host,
            query_parameter_names=query_names,
            request_mime_type=request_mime,
            request_body_fields=request_fields,
            request_body_bytes=request_size,
            response_status=response.get("status"),
            response_status_text=response.get("statusText"),
            response_mime_type=response_mime,
            response_body_fields=response_fields,
            response_body_bytes=response_size,
        ))
    return exchanges
