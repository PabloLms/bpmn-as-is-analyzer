from __future__ import annotations

from datetime import datetime, timezone
import csv
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from as_is_analyzer.correlation import keys, order, pair_events, partition, reference
from as_is_analyzer.ingestion.dynatrace_patterns import analyze_log_message
from as_is_analyzer.utils.redaction import redact_sensitive_text, redact_structure


LOG = logging.getLogger(__name__)


class TraceRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    trace_id: str | None = None
    dynatrace_trace_id: str | None = None
    span_id: str | None = None
    dynatrace_span_id: str | None = None
    parent_span_id: str | None = None
    dynatrace_parent_span_id: str | None = None
    event_id: str | None = None
    request_id: str | None = None
    attempt: int | None = None
    source_sha256: str | None = None
    _event_hash: str | None = PrivateAttr(default=None)
    service: str | None = None
    operation: str | None = None
    message: str | None = None
    log_level: str | None = None
    logger_name: str | None = None
    thread_name: str | None = None
    status: str | None = None
    record_kind: str = "unknown"
    event: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None
    source_row: int | None = None
    duration_ms: float | None = None
    duration_raw: str | None = None
    error: str | None = None
    source_file: str
    raw_fields: dict[str, Any] = Field(default_factory=dict)

    def evidence_payload(self, max_message_chars: int = 1000) -> dict[str, Any]:
        if max_message_chars < 0:
            raise ValueError("max_message_chars cannot be negative")
        payload = self.model_dump(mode="json", exclude={"raw_fields"})
        for field in ("message", "error"):
            value = payload.get(field)
            if value and len(value) > max_message_chars:
                payload[field] = value[:max_message_chars]
                payload[f"{field}_truncated"] = True
        return payload


FIELD_ALIASES = {
    "request_id": ("request_id", "requestid", "request.id", "content.requestid", "content.request_id"),
    "attempt": ("attempt", "retry.attempt", "retry_attempt", "content.attempt", "content.retry.attempt"),
    "event_id": ("event.id", "event_id", "eventid", "content.event.id", "content.eventid", "dt.event.id"),
    "dynatrace_parent_span_id": ("dt.parent_span_id", "dt.parent_spanid", "content.dt.parent_span_id"),
    "trace_id": ("content.traceid", "traceid", "trace_id", "trace.id", "traceId", "dt.trace_id", "dt.traceid"),
    "dynatrace_trace_id": ("dt.trace_id", "dt.traceid", "content.dt.trace_id", "content.dt.traceid"),
    "span_id": ("content.spanid", "span_id", "spanid", "span.id", "spanId", "dt.span_id", "dt.spanid"),
    "dynatrace_span_id": ("dt.span_id", "dt.spanid", "content.dt.span_id", "content.dt.spanid"),
    "parent_span_id": ("content.parentspanid", "content.parent_span_id", "parent_span_id", "parentspanid", "parent.span.id", "parentSpanId"),
    "service": ("componente", "component", "service", "service_name", "servicename", "dt.entity.service", "k8s.workload.name"),
    "operation": ("operation", "operation_name", "operationname", "name", "endpoint"),
    "message": ("message", "content.message"),
    "log_level": ("loglevel", "log_level", "level", "content.loglevel", "content.level", "content.log_level"),
    "logger_name": ("logger.name", "logger_name", "content.logger.name", "content.loggername", "loggername", "content.logger_name"),
    "thread_name": ("thread.name", "thread_name", "content.thread.name"),
    "status": ("status", "http.status_code", "response.status"),
    "timestamp": ("timestamp", "start_time", "starttime", "time"),
    "duration_ms": ("duration_ms", "durationms"),
    "error": ("error", "exception", "error_message", "errormessage", "content.error.stack", "error.stack"),
}


def _normalize_time(normalized, internal):
    """Prefer explicit epoch milliseconds. A wall-clock offset alone cannot establish a time zone."""
    original = normalized.get("timestamp")
    for source, value in (("content.timestamp", internal), ("timestamp", original)):
        digits = str(value).strip()
        if len(digits) == 13 and digits.isascii() and digits.isdigit():
            instant = datetime.fromtimestamp(int(digits) / 1000, timezone.utc)
            break
    else:
        return
    normalized.update(timestamp_original=original, timestamp_source=source,
                      timestamp=instant.isoformat(timespec="milliseconds"))
    if source == "timestamp" or not original:
        return
    try:
        exported = datetime.fromisoformat(str(original))
    except ValueError:
        normalized["timestamp_export_invalid"] = True
        return
    if exported.tzinfo:
        normalized["timestamp_conflict"] = exported != instant
    else:
        delta = exported - instant.replace(tzinfo=None)
        normalized["timestamp_wall_delta_ms"] = round(delta.total_seconds() * 1000)


def _normalize_row(
    row: dict[str, Any],
    source: Path,
    source_row: int,
    capture_safe_body_values: bool = False,
    log_messages: dict[tuple[str, int], str] | None = None,
) -> TraceRecord:
    lowered = {str(key).strip().lower(): value for key, value in row.items()}
    raw_row: dict[str, Any] = dict(row)
    content_key = next((key for key in row if str(key).strip().lower() == "content"), None)
    if content_key is not None and isinstance(row[content_key], str):
        try:
            parsed_content = json.loads(row[content_key])
        except json.JSONDecodeError:
            parsed_content = None
        if isinstance(parsed_content, dict):
            raw_row[content_key] = parsed_content
            for key, value in parsed_content.items():
                lowered.setdefault(str(key).strip().lower(), value)
                lowered.setdefault(f"content.{str(key).strip().lower()}", value)
    normalized: dict[str, Any] = {
        "source_file": source.as_posix(),
        "source_row": source_row,
        "raw_fields": redact_structure(raw_row),
    }
    for target, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            key = alias.lower()
            if key in lowered and lowered[key] not in (None, ""):
                normalized[target] = lowered[key]
                break
    content = raw_row.get(content_key)
    internal = content.get("timestamp") if isinstance(content, dict) else lowered.get("content.timestamp")
    _normalize_time(normalized, internal)
    attempt = str(normalized.get("attempt", "")).strip()
    normalized["attempt"] = int(attempt) if attempt.isascii() and attempt.isdigit() and len(attempt) <= 9 else None
    if "request_id" in normalized:
        normalized["request_id"] = str(normalized["request_id"]).strip() or None
    # Preserve legacy display IDs while distinguishing IDs explicitly present in the application.
    for field in ("trace_id", "span_id"):
        normalized["application_" + field] = next(
            (str(lowered[key.lower()]) for key in FIELD_ALIASES[field]
             if not key.startswith("dt.") and lowered.get(key.lower()) not in (None, "")), None)
    for key in ("duration", "elapsed"):
        if lowered.get(key) not in (None, ""):
            normalized["duration_raw"] = str(lowered[key])
            break
    for field in ("operation", "error"):
        if normalized.get(field) is not None:
            normalized[field] = redact_sensitive_text(str(normalized[field]))
    if normalized.get("message") is not None:
        event = analyze_log_message(
            str(normalized["message"]),
            str(normalized.get("logger_name") or ""),
            capture_safe_body_values=capture_safe_body_values,
        )
        if log_messages is not None and event.get("kind") == "application_log" and normalized.get("logger_name"):
            log_messages[source.as_posix(), source_row] = str(normalized["message"])
        normalized["event"] = event
        normalized["message"] = event.get("summary", "Application log event")
    if normalized.get("duration_ms") is not None:
        try:
            normalized["duration_ms"] = float(normalized["duration_ms"])
        except (TypeError, ValueError):
            normalized.pop("duration_ms")
    if normalized.get("message") or normalized.get("log_level"):
        normalized["record_kind"] = "log_event"
    elif normalized.get("span_id") or normalized.get("dynatrace_span_id"):
        normalized["record_kind"] = "span"
    elif normalized.get("operation"):
        normalized["record_kind"] = "operation"
    record = TraceRecord.model_validate(normalized)
    if record.event_id:
        raw = json.dumps(raw_row, sort_keys=True, ensure_ascii=False)
        record._event_hash = hashlib.sha256(raw.encode()).hexdigest()
    return record


def _json_rows(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))
    elif isinstance(value, dict):
        for key in ("records", "spans", "requests", "data", "items"):
            child = value.get(key)
            if isinstance(child, (dict, list)):
                yield from _json_rows(child)
                return
        yield value


def read_dynatrace(
    paths: Iterable[Path],
    capture_safe_body_values: bool = False,
    *, log_messages: dict[tuple[str, int], str] | None = None,
) -> list[TraceRecord]:
    """Read exported CSV/JSON records without mutating source files or deduplicating calls."""
    records: list[TraceRecord] = []
    for index, path in enumerate(paths, start=1):
        started = time.monotonic()
        previous_count = len(records)
        suffix = path.suffix.lower()
        LOG.debug("Leyendo Dynatrace: archivo=%d, formato=%s", index, suffix if suffix in {".csv", ".json"} else "desconocido")
        if suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                records.extend(
                    _normalize_row(row, path, row_number, capture_safe_body_values, log_messages)
                    for row_number, row in enumerate(csv.DictReader(stream), start=2)
                )
        elif suffix == ".json":
            with path.open("r", encoding="utf-8") as stream:
                records.extend(
                    _normalize_row(row, path, row_number, capture_safe_body_values, log_messages)
                    for row_number, row in enumerate(_json_rows(json.load(stream)), start=1)
                )
        with path.open("rb") as source:
            checksum = hashlib.sha256()
            for block in iter(lambda: source.read(1024 * 1024), b""):
                checksum.update(block)
            fingerprint = checksum.hexdigest()
        for record in records[previous_count:]:
            record.source_sha256 = fingerprint
        LOG.info("Dynatrace procesado: archivo=%d, registros=%d, duración=%.2fs", index, len(records) - previous_count, time.monotonic() - started)
    return records


def correlate(records: Iterable[TraceRecord]) -> dict[str, list[TraceRecord]]:
    """Agrupa por traza de aplicación o por la traza nativa en un espacio separado."""
    rows = list(records)
    groups: dict[str, list[TraceRecord]] = {}
    reserved = {getattr(row, "application_trace_id", row.trace_id) for row in rows}
    for index, record in enumerate(rows):
        group_id = getattr(record, "application_trace_id", record.trace_id)
        if not group_id:
            group_id = (f"native:{record.dynatrace_trace_id}" if record.dynatrace_trace_id
                        else f"untraced:{record.source_file}:{index}")
            while group_id in reserved:
                group_id = ":" + group_id
        groups.setdefault(group_id, []).append(record)
    for group in groups.values():
        group.sort(key=order)
    return groups


def correlate_feign_exchanges(records: Iterable[TraceRecord]) -> list[dict[str, Any]]:
    """Pair Feign request/response log events without retaining body values."""
    retained, copies = partition(records)
    assignments, _ = pair_events(retained)
    exchanges = []
    by_request = {}
    duplicate_refs = {}
    for item in copies:
        original = item["original"]
        duplicate_refs.setdefault((original["source_file"], original["source_row"]), []).append(item["copy"])
    for record, request in assignments:
        event = record.event
        kind = event["kind"]
        row = record.source_row
        if kind == "feign_request":
            client, method = event.get("client"), event.get("method")
            has_correlation_keys = any(keys(record))
            origin = f"{record.source_file}:{row}:{len(exchanges)}"
            current = {
                "id": "feign-" + hashlib.sha256(origin.encode()).hexdigest()[:20],
                "source_service": record.service,
                "attempt": record.attempt,
                "dynatrace_trace_id": record.dynatrace_trace_id,
                "dynatrace_span_id": record.dynatrace_span_id,
                "trace_id": record.trace_id,
                "span_id": record.span_id,
                "client_class": client or None,
                "client_method": method or None,
                "correlation_status": "BY_TRACE_SPAN_CLIENT_METHOD" if has_correlation_keys else "PARTIAL_IDENTIFIERS",
                "request": {
                    "http_method": event.get("http_method"),
                    "host": event.get("host"),
                    "route": event.get("route"),
                    "timestamp": record.timestamp,
                    "source_rows": [row],
                    "body_fields": [],
                    "body_observed_values": [],
                    "body_observed_payloads": [],
                    "body_parse_status": "not_observed",
                    "body_bytes": None,
                    "body_present": None,
                    "body_end_rows": [],
                    "duplicate_candidate": False,
                },
                "response": {
                    "http_status": None,
                    "duration_ms": None,
                    "timestamp": None,
                    "source_rows": [],
                    "body_fields": [],
                    "body_observed_values": [],
                    "body_observed_payloads": [],
                    "body_parse_status": "not_observed",
                    "body_bytes": None,
                    "body_present": None,
                    "body_end_rows": [],
                },
                "unclassified_body_rows": [],
                "exchange_status": "PARTIAL",
            }
            copies_at_origin = duplicate_refs.get((record.source_file, row), [])
            current["request"]["references"] = [reference(record), *copies_at_origin]
            current["request"]["source_rows"].extend(item["source_row"] for item in copies_at_origin)
            current["request"]["duplicate_candidate"] = bool(copies_at_origin)
            current["response"]["references"] = []
            exchanges.append(current)
            by_request[id(record)] = current
            continue

        current = by_request[id(request)]
        if kind == "feign_response":
            current["matched_families"] = sorted(key[0] for key in set(keys(record)).intersection(keys(request)))
        if kind == "feign_body":
            if current["response"]["http_status"] is not None:
                phase = current["response"]
            elif not current["request"]["body_end_rows"]:
                phase = current["request"]
            else:
                current["unclassified_body_rows"].append(row)
                continue
            phase["references"].append(reference(record))
            phase["source_rows"].append(row)
            phase["body_fields"].extend(event.get("body_fields", []))
            phase["body_observed_values"].extend(event.get("body_observed_values", []))
            if "body_observed_payload" in event:
                phase["body_observed_payloads"].append(event["body_observed_payload"])
            phase["body_parse_status"] = event.get("body_parse_status", "unknown")
            phase["body_present"] = bool(event.get("body_present"))
            continue

        if kind == "feign_body_end":
            phase = current["request"] if event.get("direction") == "request" else current["response"]
            phase["body_end_rows"].append(row)
            phase["body_bytes"] = event.get("body_bytes")
            phase["body_present"] = bool(event.get("body_present"))
            phase["references"].append(reference(record))
            phase["source_rows"].append(row)
            continue

        current["response"].update({
            "http_status": event.get("http_status"),
            "duration_ms": event.get("duration_ms"),
            "timestamp": record.timestamp,
        })
        current["response"]["references"].append(reference(record))
        current["response"]["source_rows"].append(row)
        current["exchange_status"] = "RESPONSE_OBSERVED"

    for exchange in exchanges:
        if exchange["request"]["body_end_rows"] and exchange["response"]["http_status"] is not None:
            exchange["exchange_status"] = "REQUEST_AND_RESPONSE_OBSERVED"
        if exchange["request"]["duplicate_candidate"]:
            exchange["request"]["observation_status"] = "DUPLICATE_CANDIDATE"
        else:
            exchange["request"]["observation_status"] = "SINGLE_REQUEST_RECORD"
    return exchanges
