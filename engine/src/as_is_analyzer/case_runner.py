from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import subprocess
import time
from collections import Counter, defaultdict
from as_is_analyzer.locations import catalog_file
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from as_is_analyzer.artifact_catalog.catalog import _slug
from as_is_analyzer.case_management import CaseManifest, CaseMode, CaseRequest, _file_reference, create_case
from as_is_analyzer.cgr_cache import source_fingerprint
from as_is_analyzer.code_analysis.build_files import analyze_build_files
from as_is_analyzer.code_analysis.java import analyze_target
from as_is_analyzer.code_analysis.java_graph import analyze_java_graph
from as_is_analyzer.code_analysis.java_logging import resolve_logs
from as_is_analyzer.code_analysis.sootup import analyze_bytecode
from as_is_analyzer.feign_resolution import _load_environment_properties, resolve_feign_clients
from as_is_analyzer.interaction_analysis import analyze_interactions
from as_is_analyzer.graph_enrichment import GraphResult, enrich_case_with_graph
from as_is_analyzer.correlation import correlation_report
from as_is_analyzer.ingestion.dynatrace import TraceRecord, correlate, correlate_feign_exchanges, read_dynatrace
from as_is_analyzer.ingestion.har import HarExchange, read_har
from as_is_analyzer.microservice_catalog import (
    MicroserviceCatalog,
    MicroserviceConfig,
    configuration_files_for,
    load_catalog,
)
from as_is_analyzer.toon.codec import serialize_evidence


LOG = logging.getLogger(__name__)


def _merge_graphs(graphs: list[dict]) -> dict:
    list_fields = (
        "parse_errors", "entrypoint_method_ids", "reachable_method_ids", "methods", "call_edges",
        "feign_method_ids", "unresolved_calls", "branches", "exceptions", "tables", "feign_clients",
    )
    merged = {field: [] for field in list_fields}
    for graph in graphs:
        for field in list_fields:
            merged[field].extend(graph.get(field, []))
    for field in ("entrypoint_method_ids", "reachable_method_ids"):
        merged[field] = sorted(set(merged[field]))
    merged["engine"] = "tree-sitter-java"
    merged["analysis_status"] = "PARTIAL" if any(graph["analysis_status"] == "PARTIAL" for graph in graphs) else "IMPLEMENTED"
    merged["java_file_count"] = sum(graph["java_file_count"] for graph in graphs)
    for field in ("total_method_count", "scoped_method_count", "omitted_unreachable_method_count", "total_call_count", "scoped_call_count"):
        merged[field] = sum(graph.get(field, 0) for graph in graphs)
    merged["limitations"] = sorted({item for graph in graphs for item in graph.get("limitations", [])})
    return merged


def _spring_profiles(service, environment, catalog):
    if environment not in service.environments:
        return None, "UNSPECIFIED"
    configured = service.environments[environment].profiles
    if configured:
        return configured, "CATALOG"
    if catalog is None:
        catalog = MicroserviceCatalog()
    properties, _, _ = _load_environment_properties(service, environment, catalog)
    value = properties.get("spring.profiles.active", "")
    if not value:
        indexed = [(int(match[1]), entry) for prop, entry in properties.items()
                   if (match := re.fullmatch(r"spring\.profiles\.active\[(\d+)\]", prop))]
        value = ",".join(entry for _, entry in sorted(indexed))
    if "${" in value:
        return None, "UNRESOLVED_PROPERTY"
    profiles = [token.strip() for token in value.split(",") if token.strip()]
    return (profiles, "SPRING_CONFIG") if profiles else ([], "DEFAULT")


def _analyze_service(service: MicroserviceConfig, *, semantic: bool = True,
                     environment: str | None = None, catalog: MicroserviceCatalog | None = None,
                     log_sites: list | None = None) -> dict:
    source_roots = [path for path in service.source_roots if path.is_dir()]
    if not source_roots and service.repository_path.is_dir():
        conventional = service.repository_path / "src" / "main" / "java"
        source_roots = [conventional] if conventional.is_dir() else []
    joint = semantic and bool(source_roots) and all(
        path.resolve().is_relative_to(service.repository_path.resolve()) for path in source_roots
    )
    analyses = [analyze_target(path, include_graph=False) if joint else analyze_target(path)
                for path in source_roots]
    if joint:
        profiles, source = _spring_profiles(service, environment, catalog)
        graph = analyze_java_graph(service.repository_path, source_roots=[p.resolve() for p in source_roots],
                                   semantic=True, profiles=profiles, log_sites=log_sites)
        graph["spring_profile_source"] = source
    else:
        graph = _merge_graphs([analysis["java_graph"] for analysis in analyses])
    if joint:
        for path, analysis in zip(source_roots, analyses):
            prefix = path.resolve().relative_to(service.repository_path.resolve())
            for item in [*analysis["controllers"], *analysis["http_client_references"]]:
                item["file"] = (prefix / item["file"]).as_posix()
    controllers = [controller for analysis in analyses for controller in analysis["controllers"]]
    http_clients = [client for analysis in analyses for client in analysis["http_client_references"]]
    build_files = analyze_build_files(service.repository_path) if service.repository_path.is_dir() else {"build_files": []}
    return {
        "service_id": service.service_id,
        "display_name": service.display_name,
        "repository_path": service.repository_path.as_posix(),
        "source_roots": [path.as_posix() for path in source_roots],
        "analysis_status": "PARTIAL" if not source_roots or graph["analysis_status"] == "PARTIAL" else "IMPLEMENTED",
        "controllers": controllers,
        "http_client_references": http_clients,
        "build_files": build_files["build_files"],
        "java_graph": graph,
    }


def _safe_endpoint_path(value: str) -> str:
    parsed = urlparse(value)
    path = parsed.path if parsed.scheme else value.split("?", 1)[0]
    return "/" + path.strip("/") if path.strip("/") else "/"


def _route_matches(pattern: str, actual: str) -> bool:
    pattern_parts = [part for part in pattern.strip("/").split("/") if part]
    actual_parts = [part for part in actual.strip("/").split("/") if part]
    if len(pattern_parts) != len(actual_parts):
        return False
    return all(
        (part.startswith("{") and part.endswith("}")) or part.casefold() == actual_part.casefold()
        for part, actual_part in zip(pattern_parts, actual_parts)
    )


def _route_specificity(pattern: str, actual: str) -> tuple[int, int] | None:
    if not _route_matches(pattern, actual):
        return None
    pattern_parts = [part for part in pattern.strip("/").split("/") if part]
    exact = all(not (part.startswith("{") and part.endswith("}")) for part in pattern_parts)
    literal_parts = sum(
        not (part.startswith("{") and part.endswith("}")) for part in pattern_parts
    )
    return int(exact), literal_parts


def _configured_classpath(service: MicroserviceConfig, environment_name: str | None) -> tuple[list[Path], list[Path]]:
    bytecode = [path for path in service.bytecode_roots if path.exists()]
    classpath = []
    environment = service.environments.get(environment_name or "")
    if environment:
        classpath.extend(path for path in environment.classpath_entries if path.exists())
        if environment.classpath_file and environment.classpath_file.is_file():
            content = environment.classpath_file.read_text(encoding="utf-8", errors="replace").strip()
            for item in content.split(os.pathsep):
                resolved = Path(item.strip().strip('"'))
                if resolved.exists():
                    classpath.append(resolved.resolve())
    return list(dict.fromkeys(bytecode)), list(dict.fromkeys(classpath))


def _capture_safe_body_values(environment_name: str | None) -> bool:
    # A non-production profile alone does not establish that the input is synthetic.
    return (os.getenv("AS_IS_SYNTHETIC_PAYLOADS") == "1"
            and (environment_name or "").casefold() in {"dev", "uat"})


def _verified_source_fingerprint(repository: Path) -> str | None:
    if not repository.is_dir():
        return None
    try:
        return source_fingerprint(repository)
    except (OSError, ValueError) as error:
        LOG.warning("No se pudo calcular la huella de fuente: tipo=%s", type(error).__name__)
        return None


def _resolve_observed_components(records: list[TraceRecord], catalog: MicroserviceCatalog) -> list[dict]:
    aliases: dict[str, set[str]] = defaultdict(set)
    for service in catalog.services:
        for value in (service.service_id, service.display_name, *service.aliases):
            if value and value.strip():
                aliases[value.strip().casefold()].add(service.service_id)
    components: dict[str, dict] = {}
    for record in records:
        name = (record.service or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key not in components:
            candidates = aliases.get(key, set())
            resolution = "EXACT"
            if not candidates and key.endswith("-boot"):
                candidates = aliases.get(key.removesuffix("-boot"), set())
                resolution = "BOOT_SUFFIX"
            components[key] = {
                "component": name,
                "service_id": next(iter(candidates)) if len(candidates) == 1 else None,
                "candidate_service_ids": sorted(candidates),
                "resolution": resolution if len(candidates) == 1 else "AMBIGUOUS" if candidates else "UNRESOLVED",
                "record_count": 0,
            }
        components[key]["record_count"] += 1
    return list(components.values())


def _manifest_configuration_sources(
    catalog: MicroserviceCatalog, service_ids: list[str], environment_name: str | None
) -> list[dict]:
    sources = []
    for service_id in service_ids:
        service = next(item for item in catalog.services if item.service_id == service_id)
        environment = service.environments.get(environment_name or "")
        if environment is None:
            continue
        paths = [
            ("source_root", path) for path in service.source_roots
        ] + [
            ("bytecode_root", path) for path in service.bytecode_roots
        ] + [
            ("environment_config", path) for path in configuration_files_for(service, catalog, environment_name)
        ] + [
            ("classpath_entry", path) for path in environment.classpath_entries
        ]
        if environment.classpath_file:
            paths.append(("classpath_file", environment.classpath_file))
        for kind, path in paths:
            config_repo = None
            if kind == "environment_config" and environment.configuration_repository_id:
                config_repo = next((
                    item for item in catalog.configuration_repositories
                    if item.repository_id == environment.configuration_repository_id
                ), None)
                if config_repo is not None:
                    try:
                        path.relative_to(config_repo.repository_path)
                        kind = "configuration_repository_file"
                    except ValueError:
                        pass
            exists = path.exists()
            try:
                reference_root = config_repo.repository_path if config_repo is not None else service.repository_path
                reference = path.relative_to(reference_root).as_posix()
            except ValueError:
                reference = path.as_posix()
            digest = None
            if path.is_file():
                hasher = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        hasher.update(block)
                digest = hasher.hexdigest()
            sources.append({
                "service_id": service_id,
                "environment": environment_name,
                "kind": kind,
                "path": reference,
                "exists": exists,
                "sha256": digest,
            })
    return sources


def _match_routes(service_analysis: dict, observations: list[dict]) -> list[dict]:
    matches = []
    methods = service_analysis["java_graph"]["methods"]
    for observation in observations:
        if observation.get("observation_source") == "dynatrace_server_log" and not observation.get("service_id"):
            continue
        if observation.get("service_id") and observation["service_id"] != service_analysis["service_id"]:
            continue
        path = _safe_endpoint_path(observation["url"])
        method = observation["method"].upper()
        candidates = []
        for java_method in methods:
            if not java_method.get("entrypoint"):
                continue
            for endpoint in java_method.get("endpoints", []):
                if endpoint["method"] != method:
                    continue
                specificity = _route_specificity(endpoint["path"], path)
                if specificity is not None:
                    candidates.append((specificity, java_method, endpoint))
        if candidates:
            best_specificity = max(item[0] for item in candidates)
            for _, java_method, endpoint in candidates:
                if _route_specificity(endpoint["path"], path) != best_specificity:
                    continue
                matches.append({
                        "service_id": service_analysis["service_id"],
                        "http_method": method,
                        "safe_path": path,
                        "matched_path": endpoint["path"],
                        "method_id": java_method["id"],
                        "qualified_class": java_method["qualified_class"],
                        "method_name": java_method["name"],
                        "source": java_method["source"],
                        "line": java_method["line"],
                        "evidence_status": "CODE_CONFIRMED",
                        "observation_source": observation.get("observation_source"),
                        "observation_source_file": observation.get("source_file"),
                        "observation_source_row": observation.get("source_row"),
                        "trace_id": observation.get("trace_id"),
                        "observation_status": "OBSERVED" if observation.get("observation_source") in {"har", "dynatrace_server_log"} else "UNKNOWN",
                    })
    unique = {}
    for match in matches:
        unique[(match["service_id"], match["method_id"], match["safe_path"], match["http_method"],
            match["observation_source"], match["observation_source_file"],
            match["observation_source_row"], match["trace_id"])] = match
    return list(unique.values())


def _dynatrace_http_observations(records: list[TraceRecord], catalog: MicroserviceCatalog) -> list[dict]:
    service_aliases = {
        item["component"].casefold(): item["service_id"]
        for item in _resolve_observed_components(records, catalog)
    }
    observations = []
    for record in records:
        event = record.event
        if event.get("kind") != "http_server_request" or not event.get("route"):
            continue
        component = (record.service or "").strip().casefold()
        observations.append({
            "url": event["route"],
            "method": event.get("http_method", "UNKNOWN"),
            "trace_id": record.trace_id,
            "source_row": record.source_row,
            "source_file": record.source_file,
            "service_id": service_aliases.get(component),
            "observation_source": "dynatrace_server_log",
        })
    return observations


def _resolve_feign_routes(service_results: list[dict]) -> tuple[list[dict], list[dict]]:
    services = {service["service_id"]: service for service in service_results if service.get("source_snapshot_status") not in {"SOURCE_CHANGED", "UNVERIFIED"}}
    edges = []
    unresolved = []
    for source in service_results:
        for client in source["resolved_feign_clients"]:
            if client.get("resolution") == "dynamic_uri":
                continue
            target_id = client.get("target_service_id")
            target = services.get(target_id) if target_id else None
            if target is None:
                unresolved.append({
                    "source_service_id": source["service_id"],
                    "client_name": client.get("client_name"),
                    "target_service_id": target_id,
                    "resolution": "target_not_selected_or_unresolved",
                    "evidence_status": client["evidence_status"],
                })
                continue
            target_methods = target["java_graph"]["methods"]
            matched_route = False
            unresolved_path = False
            for contract_endpoint in client.get("endpoints", []):
                if not contract_endpoint.get("path_resolved") or not contract_endpoint.get("path"):
                    unresolved_path = True
                    continue
                candidates = [
                    (specificity, method, endpoint)
                    for method in target_methods if method.get("entrypoint", True)
                    for endpoint in method.get("endpoints", [])
                    if endpoint["method"] == contract_endpoint["http_method"]
                    and (specificity := _route_specificity(endpoint["path"], contract_endpoint["path"])) is not None
                ]
                if candidates:
                    best_specificity = max(item[0] for item in candidates)
                    candidates = [item for item in candidates if item[0] == best_specificity]
                for _, target_method, target_endpoint in candidates:
                    matched_route = True
                    edges.append({
                        "source_service_id": source["service_id"],
                        "source_interface": client.get("qualified_interface"),
                        "source_method_id": contract_endpoint["method_id"],
                        "target_service_id": target_id,
                        "target_method_id": target_method["id"],
                        "http_method": contract_endpoint["http_method"],
                        "path": contract_endpoint["path"],
                        "resolution": "feign_contract_and_target_route_match",
                        "evidence_status": client["evidence_status"],
                        "source_evidence": {"file": contract_endpoint["source"], "line": contract_endpoint["line"]},
                        "target_evidence": {"file": target_method["source"], "line": target_method["line"]},
                    })
            if not matched_route:
                unresolved.append({
                    "source_service_id": source["service_id"],
                    "client_name": client.get("client_name"),
                    "target_service_id": target_id,
                    "resolution": "feign_path_property_unresolved" if unresolved_path else "feign_contract_route_not_found_in_target",
                    "evidence_status": "UNKNOWN",
                })
    return edges, unresolved


def _link_feign_contracts(
    exchanges: list[dict],
    service_results: list[dict],
    catalog: MicroserviceCatalog,
) -> list[dict]:
    services = {service["service_id"]: service for service in service_results}
    source_records = [TraceRecord(source_file="", service=exchange.get("source_service")) for exchange in exchanges]
    service_aliases = {
        item["component"].casefold(): item["service_id"]
        for item in _resolve_observed_components(source_records, catalog)
    }

    for exchange in exchanges:
        source_service_id = service_aliases.get(
            (exchange.get("source_service") or "").strip().casefold()
        )
        exchange["source_service_id"] = source_service_id
        exchange["contract_status"] = "SOURCE_SERVICE_UNRESOLVED"
        if source_service_id not in services:
            continue

        source = services[source_service_id]
        methods_by_id = {method["id"]: method for method in source["java_graph"]["methods"]}
        candidates = []
        for client in source["resolved_feign_clients"]:
            interface_name = client.get("interface") or ""
            qualified_interface = client.get("qualified_interface") or ""
            if exchange.get("client_class") not in {
                interface_name,
                qualified_interface.rsplit(".", 1)[-1],
            }:
                continue
            for endpoint in client.get("endpoints", []):
                method = methods_by_id.get(endpoint.get("method_id"))
                if method and method.get("name") == exchange.get("client_method"):
                    candidates.append((client, method))

        distinct = {
            (client.get("qualified_interface"), method["id"]): (client, method)
            for client, method in candidates
        }
        if len(distinct) != 1:
            exchange["contract_status"] = "AMBIGUOUS" if distinct else "NOT_FOUND"
            continue

        client, method = next(iter(distinct.values()))
        endpoints = [
            endpoint for endpoint in client.get("endpoints", [])
            if endpoint.get("method_id") == method["id"]
        ]
        exchange.update({
            "contract_status": "CODE_CONFIRMED",
            "source_interface": client.get("qualified_interface"),
            "client_method_id": method["id"],
            "client_method_source": method["source"],
            "client_method_line": method["line"],
            "contract_endpoints": [
                {
                    "http_method": endpoint.get("http_method"),
                    "path": endpoint.get("path"),
                    "path_resolved": endpoint.get("path_resolved"),
                    "source": endpoint.get("source"),
                    "line": endpoint.get("line"),
                }
                for endpoint in endpoints
            ],
            "configured_target_service_id": client.get("target_service_id"),
            "configured_target_resolution": client.get("resolution"),
        })
    return exchanges


def _trace_correlations(har: list[HarExchange], traces: dict[str, list[TraceRecord]]) -> list[dict]:
    results = []
    for exchange in har:
        if exchange.trace_id:
            records = traces.get(exchange.trace_id, [])
            results.append({
                "har_row": exchange.source_row,
                "trace_id": exchange.trace_id,
                "status": "TRACE_ID_MATCH" if records else "TRACE_ID_NOT_FOUND",
                "dynatrace_rows": [record.source_row for record in records],
                "dynatrace_record_refs": [{"source_file": record.source_file, "source_row": record.source_row} for record in records],
                "span_ids": sorted({record.span_id for record in records if record.span_id}),
            })
        else:
            results.append({
                "har_row": exchange.source_row,
                "trace_id": None,
                "status": "NO_TRACE_ID",
                "dynatrace_rows": [],
                "dynatrace_record_refs": [],
                "span_ids": [],
            })
    return results


def _markdown_context(manifest: CaseManifest, payload: dict) -> str:
    lines = [
        f"# Contexto del caso {manifest.case_id}",
        "",
        f"- Escenario: `{manifest.mode.value}`",
        f"- Entorno: `{manifest.environment or 'no especificado'}`",
        f"- Servicios seleccionados: {', '.join(manifest.service_ids) or 'ninguno registrado'}",
        "- Ejecución de aplicaciones: no realizada",
        "",
        "## Evidencia observada",
        "",
        f"- Intercambios HAR: {len(payload['har_exchanges'])}",
        f"- Registros Dynatrace: {payload['summary']['dynatrace_records']}",
        f"- Traces Dynatrace: {payload['summary']['trace_groups']}",
        f"- Correlaciones HAR-Dynatrace por `traceId`: {sum(item['status'] == 'TRACE_ID_MATCH' for item in payload['trace_correlations'])}",
        f"- Requests HTTP servidor detectados en Dynatrace: {payload['summary']['dynatrace_http_observations']}",
        f"- Bodies Feign con estructura: {payload['summary']['feign_request_bodies_with_shape']} requests y {payload['summary']['feign_response_bodies_with_shape']} responses; {payload['summary']['feign_request_observed_values']} valores en requests y {payload['summary']['feign_response_observed_values']} en responses. Política: `{payload['body_value_policy']}`. Por defecto se guardan sólo rutas y tipos de los cuerpos Feign. La captura completa requiere datos sintéticos y activación expresa. Trata los artefactos como confidenciales.",
        f"- Intercambios Feign correlacionados: {payload['summary']['feign_exchanges']}; con respuesta observada: {payload['summary']['feign_exchanges_with_response']}; contratos de código asociados: {payload['summary']['feign_exchanges_with_contract']}",
        f"- SQL observado: {payload['summary']['sql_operations']} operaciones; {payload['summary']['sql_table_references']} referencias de tabla",
        f"- Estructura SQL: {payload['summary']['sql_structures_parsed']} parseadas; {payload['summary']['sql_structures_unparsed']} no disponibles. No se guardan literales ni texto completo.",
        f"- Eventos de mensajería: {payload['summary']['messaging_events']}; intercambios SOAP: {payload['summary']['soap_events']}",
        "- El detalle de trazas, observaciones HTTP, intercambios Feign, SQL y mensajería está en el archivo de evidencia indicado por `manifest.json`; este documento es sólo un resumen.",
        "",
        "## Servicios y código",
        "",
    ]
    for component in payload.get("observed_components", []):
        target = component["service_id"] or "sin resolver"
        lines.append(
            f"- Componente `{component['component']}`: `{target}` "
            f"({component['resolution']}; {component['record_count']} registros)."
        )
    if payload.get("observed_components"):
        lines.append("")
    if payload.get("missing_environment_services"):
        lines.extend([
            "- Entorno no configurado para: " + ", ".join(payload["missing_environment_services"]) + ". No se resolvieron sus propiedades Feign ni su bytecode.",
            "",
        ])
    if payload.get("missing_repository_services"):
        lines.extend([
            "- Repositorios no disponibles: " + ", ".join(payload["missing_repository_services"]) + ". Revisa sus rutas en el catálogo.",
            "",
        ])
    if not payload["services"]:
        lines.extend([
            "No se resolvieron microservicios: no se analizaron repositorios ni se vincularon rutas o contratos Java. "
            "La telemetría permanece disponible en el archivo de evidencia; revisa los componentes y el catálogo.",
            "",
        ])
    for service in payload["services"]:
        graph = service["java_graph"]
        lines.extend([
            f"### {service['display_name']} (`{service['service_id']}`)",
            "",
            f"- Repositorio configurado: `{service['repository_path']}`",
            f"- Estado del análisis estático: `{service['analysis_status']}`",
            f"- Huella de fuente durante el análisis: `{service.get('source_snapshot_status', 'UNVERIFIED')}`",
            f"- Motor Java: {graph['engine']}, proveedor semántico: {graph.get('semantic_provider', 'DISABLED')}",
            f"- Implementaciones candidatas: {len(graph.get('implementation_edges', []))}",
            f"- Perfiles Spring: {graph.get('spring_profiles')}, proxies: {graph.get('spring_proxy_count', 0)}",
            f"- Métodos alcanzables/contrato: {graph['scoped_method_count']}/{graph['total_method_count']}; "
            f"omitidos por no ser alcanzables: {graph['omitted_unreachable_method_count']}",
            f"- Llamadas alcanzables resueltas: {len(graph['call_edges'])}; no resueltas: {len(graph['unresolved_calls'])}",
            f"- Ramas: {len(graph['branches'])}; excepciones: {len(graph['exceptions'])}; tablas explícitas: {len(graph['tables'])}",
            f"- Clientes Feign: {len(service['resolved_feign_clients'])}",
            f"- Bytecode para SootUp: {service['bytecode_status']}",
            "",
        ])
        for client in service["resolved_feign_clients"]:
            target = client["target_service_id"] or "destino no resuelto"
            location = f" en `{client['url_location']}`" if client.get("url_location") else ""
            url_origin = f"; propiedad `{client['url_property']}`" if client.get("url_property") else ""
            if client.get("url_config_source"):
                url_origin += f" en `{client['url_config_source']}`"
            lines.append(f"  - Feign `{client.get('client_name') or client.get('context_id')}` → `{target}` ({client['resolution']}; {client['evidence_status']}){location}{url_origin}")
            if client.get("resolution_conflict"):
                lines.append("    - Advertencia: el override manual no coincide con los candidatos del hostname configurado.")
            for alternative in client.get("configured_alternatives", []):
                candidates = ", ".join(alternative["hostname_candidates"]) or "sin candidato único"
                lines.append(
                    f"    - Configuración alternativa `{alternative['property']}` en `{alternative['config_source']}`: "
                    f"`{alternative['url_location']}` → `{candidates}`; uso por este cliente no confirmado."
                )
        if graph["tables"]:
            lines.append("- Tablas con anotación explícita: " + ", ".join(f"`{item['name']}` ({item['source']}:{item['line']})" for item in graph["tables"]))
        if graph["exceptions"]:
            lines.append("- Excepciones estáticas:")
            for item in graph["exceptions"][:100]:
                detail = item.get("declaration") or "declaración no disponible"
                lines.append(f"  - `{item['kind']}` `{detail}` en `{item['source']}:{item['line']}`.")
        if graph["branches"]:
            lines.append("- Condiciones estáticas (no son reglas de negocio confirmadas):")
            for item in graph["branches"][:100]:
                condition = item.get("condition") or "condición no extraída"
                lines.append(f"  - `{item['kind']}` `{condition}` en `{item['source']}:{item['line']}`.")
        for soot_graph in service["sootup"]:
            entry = soot_graph.get("entry_signatures", ["entrypoint"])[0]
            lines.append(f"- SootUp `{soot_graph.get('analysis_status')}`: {soot_graph.get('call_count', 0)} llamadas desde `{entry}`.")
            for call in soot_graph.get("calls", [])[:200]:
                lines.append(f"  - `{call['source']}` → `{call['target']}` (línea {call['line']}).")
        for limitation in graph["limitations"]:
            lines.append(f"  - Límite: {limitation}")
        lines.append("")
    lines.extend([
        "## Rutas Java coincidentes",
        "",
    ])
    if payload["route_matches"]:
        for match in payload["route_matches"]:
            source_ref = f"{match['observation_source']} fila {match['observation_source_row']}" if match.get("observation_source_row") else match.get("observation_source") or "objetivo indicado"
            lines.append(
                f"- `{match['http_method']} {match['safe_path']}` ({match['observation_status']}, {source_ref}) "
                f"→ `{match['qualified_class']}#{match['method_name']}` ({match['evidence_status']}) "
                f"en `{match['source']}:{match['line']}`."
            )
    else:
        lines.append("No se encontró una ruta estática exacta para las observaciones seleccionadas; no se infirió una coincidencia.")
    lines.extend(["", "## Comunicación entre microservicios por Feign", ""])
    if payload["feign_edges"]:
        for edge in payload["feign_edges"]:
            lines.append(
                f"- `{edge['source_service_id']}` `{edge['source_interface']}` → "
                f"`{edge['target_service_id']}` `{edge['http_method']} {edge['path']}` "
                f"({edge['evidence_status']}; `{edge['resolution']}`)."
            )
    else:
        lines.append("No se confirmaron rutas Feign entre los servicios seleccionados.")
    interactions = payload.get("static_interactions", {})
    for site in interactions.get("callbacks", []):
        lines.append(f"- Callback condicional `{site['field']}` → `{site.get('target')}` "
                     f"({site['resolution']}, {site['source']}:{site['line']}).")
    for queue in interactions.get("queues", []):
        lines.append(f"- RabbitMQ `{queue['service']}` {queue['role']} `{queue['queue']}` "
                     f"({', '.join(queue['peers']) or 'sin contraparte en alcance'}).")
    for item in payload["unresolved_feign"]:
        lines.append(
            f"- Pendiente: `{item['source_service_id']}` cliente `{item.get('client_name')}` → "
            f"`{item.get('target_service_id') or 'destino desconocido'}` ({item['resolution']})."
        )
    lines.extend([
        "",
        "## Interpretación pendiente",
        "",
        "Las llamadas no resueltas, las condiciones y las diferencias entre entornos deben revisarse antes de modelar actividades o reglas de negocio. Los logs son observaciones técnicas, no pasos funcionales por sí mismos.",
        "",
    ])
    return "\n".join(lines)


def run_case(
    request: CaseRequest,
    work_root: Path | None = None,
    catalog_path: Path | None = None,
    evidence_format: str = "toon",
    prepare_v2: bool = False,
    on_graph_start: Callable[[Path], None] | None = None,
    java_frontend: str = "heuristic",
    on_progress: Callable[[dict], None] | None = None,
) -> tuple[CaseManifest, Path]:
    started = time.monotonic()
    def report_progress(phase: str, fraction: float, message: str) -> None:
        if on_progress:
            on_progress({"phase": phase, "fraction": max(0.0, min(1.0, fraction)), "message": message})

    report_progress("inputs", 0.02, "Leyendo y validando entradas…")
    LOG.info("Iniciando caso: modo=%s, entorno=%s, archivos_dynatrace=%d, har=%s", request.mode.value, request.environment or "no especificado", len(request.dynatrace_paths), bool(request.har_path))
    LOG.debug("Cargando catálogo local y calculando hashes de entrada")
    catalog_path = catalog_path or catalog_file()
    catalog = load_catalog(catalog_path) if catalog_path.is_file() else MicroserviceCatalog()
    inputs = [(path, "dynatrace") for path in request.dynatrace_paths]
    if request.har_path:
        inputs.append((request.har_path, "har"))
    input_hashes = {path: _file_reference(path, kind).sha256 for path, kind in inputs}
    capture_body_values = _capture_safe_body_values(request.environment)
    body_value_policy = "SYNTHETIC_FULL_BODY_VALUES" if capture_body_values else "STRICT_SHAPE_ONLY"
    # Match before the evidence export truncates or omits long diagnostics.
    log_messages = {} if request.environment and catalog.services else None
    dynatrace_records = read_dynatrace(
        request.dynatrace_paths,
        capture_safe_body_values=capture_body_values, log_messages=log_messages,
    )
    LOG.debug("Ingesta Dynatrace completada; leyendo HAR si está presente")
    har_exchanges = read_har(request.har_path) if request.har_path else []
    LOG.info("Entradas leídas: registros_dynatrace=%d, intercambios_har=%d", len(dynatrace_records), len(har_exchanges))
    report_progress("inputs", 0.08, "Entradas leídas; resolviendo componentes…")
    if any(_file_reference(path, kind).sha256 != input_hashes[path] for path, kind in inputs):
        raise ValueError("An input file changed while the case was being read")
    observed_components = _resolve_observed_components(dynatrace_records, catalog)
    service_ids = request.service_ids if request.mode is CaseMode.ENDPOINT_ONLY else list(dict.fromkeys(
        component["service_id"] for component in observed_components if component["service_id"]
    ))
    report_progress(
        "scope", 0.10, f"Alcance resuelto: {len(service_ids)} microservicios."
    )
    LOG.info("Componentes detectados=%d, servicios resueltos=%d, componentes sin resolver=%d", len(observed_components), len(service_ids), sum(item["service_id"] is None for item in observed_components))
    LOG.debug("Servicios del alcance: %s", ", ".join(service_ids) or "ninguno")
    if any(item["service_id"] is None for item in observed_components):
        LOG.warning("Hay componentes desconocidos o ambiguos; revisa el contexto y el catálogo")
    services_by_id = {service.service_id: service for service in catalog.services}
    missing_services = set(service_ids) - set(services_by_id)
    if missing_services:
        raise ValueError(f"Services missing from local catalog: {', '.join(sorted(missing_services))}")
    missing_repositories = [service_id for service_id in service_ids if not services_by_id[service_id].repository_path.is_dir()]
    missing_environments = []
    if request.environment:
        missing_environments = [
            service_id for service_id in service_ids
            if request.environment not in services_by_id[service_id].environments
        ]
        if missing_environments and request.mode is CaseMode.ENDPOINT_ONLY:
            raise ValueError(
                f"Environment {request.environment!r} is not configured for: {', '.join(sorted(missing_environments))}"
            )
    if missing_repositories or missing_environments:
        LOG.warning("Alcance incompleto: repositorios_ausentes=%d, entornos_no_configurados=%d", len(missing_repositories), len(missing_environments))

    case_request = request.model_copy(update={"service_ids": service_ids})
    manifest, case_dir = create_case(case_request, work_root)
    LOG.info("Caso creado: %s", manifest.case_id)
    if any(item.sha256 != input_hashes[item.path] for item in manifest.input_files):
        raise ValueError("An input file changed while the case was being created")
    manifest.service_ids = service_ids
    manifest.environment = request.environment
    if catalog_path.is_file():
        manifest.microservice_catalog_sha256 = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
        manifest.environment_profiles = {
            service_id: services_by_id[service_id].environments[request.environment].profiles
            for service_id in service_ids
            if request.environment and request.environment in services_by_id[service_id].environments
        }
        manifest.configuration_sources = _manifest_configuration_sources(
            catalog, service_ids, request.environment
        )

    trace_groups = correlate(dynatrace_records)
    event_counts = Counter(record.event.get("kind", "application_log") for record in dynatrace_records)
    sql_table_references = sum(len(record.event.get("tables", [])) for record in dynatrace_records)
    observations = [
        {"url": exchange.safe_url, "method": exchange.method, "trace_id": exchange.trace_id, "source_row": exchange.source_row, "source_file": exchange.source_file, "observation_source": "har"}
        for exchange in har_exchanges
    ]
    dynatrace_http_observations = _dynatrace_http_observations(dynatrace_records, catalog)
    observations.extend(dynatrace_http_observations)
    if request.endpoint:
        observations.append({
            "url": request.endpoint,
            "method": request.http_method,
            "trace_id": None,
            "source_row": None,
        })

    log_sites = defaultdict(list)
    service_results = []
    route_matches = []
    for service_index, service_id in enumerate(service_ids, start=1):
        service_started = time.monotonic()
        LOG.info("Analizando código [%d/%d]: servicio=%s", service_index, len(service_ids), service_id)
        service = services_by_id[service_id]
        source_before = _verified_source_fingerprint(service.repository_path)
        result = _analyze_service(service, environment=request.environment, catalog=catalog,
                                  log_sites=log_sites[service_id] if log_messages else None)
        source_after = _verified_source_fingerprint(service.repository_path)
        snapshot_status = "UNVERIFIED" if source_before is None or source_after is None else "VERIFIED" if source_before == source_after else "SOURCE_CHANGED"
        result["source_snapshot_status"] = snapshot_status
        result["source_fingerprint"] = source_after if snapshot_status == "VERIFIED" else None
        if snapshot_status != "VERIFIED":
            result["analysis_status"] = "PARTIAL"
            LOG.warning("Fuente no verificable para servicio=%s, estado=%s", service_id, snapshot_status)
        environment_name = request.environment or ""
        methods_by_class: dict[str, list[dict]] = defaultdict(list)
        for method in result["java_graph"]["methods"]:
            methods_by_class[method["qualified_class"]].append(method)
        feign_clients = []
        for client in result["java_graph"]["feign_clients"]:
            feign_clients.append({
                **client,
                "methods": methods_by_class.get(client.get("qualified_interface"), []),
            })
        result["resolved_feign_clients"] = resolve_feign_clients(
            service_id, environment_name, feign_clients, catalog
        ) if environment_name and service_id not in missing_environments and snapshot_status == "VERIFIED" else []
        matched_routes = _match_routes(result, observations) if snapshot_status == "VERIFIED" else []
        route_matches.extend(matched_routes)

        bytecode_roots, classpath = _configured_classpath(service, request.environment) if service_id not in missing_environments else ([], [])
        sootup_results = []
        if bytecode_roots:
            for match_index, match in enumerate(matched_routes, start=1):
                LOG.debug("SootUp: servicio=%s, ruta=%d/%d", service_id, match_index, len(matched_routes))
                try:
                    sootup_results.append(analyze_bytecode(
                        bytecode_roots=bytecode_roots,
                        classpath_entries=classpath,
                        entry_class=match["qualified_class"],
                        entry_method=match["method_name"],
                        work_dir=case_dir / "sootup" / _slug(service_id),
                    ))
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    LOG.warning("SootUp no disponible para servicio=%s, tipo=%s", service_id, type(error).__name__)
                    sootup_results.append({
                        "entry_class": match["qualified_class"],
                        "entry_method": match["method_name"],
                        "analysis_status": "FAILED",
                        "error_type": type(error).__name__,
                    })
        result["sootup"] = sootup_results
        result["bytecode_status"] = "AVAILABLE" if bytecode_roots else "NOT_CONFIGURED_OR_NOT_BUILT"
        service_results.append(result)
        service_fraction = service_index / len(service_ids) if service_ids else 1.0
        report_progress(
            "java", 0.10 + 0.35 * service_fraction,
            f"Análisis Java [{service_index}/{len(service_ids)}]: {service_id}",
        )
        LOG.debug("Código analizado: servicio=%s, métodos=%d, rutas=%d, feign=%d, sootup=%s, duración=%.2fs", service_id, result["java_graph"]["scoped_method_count"], len(matched_routes), len(result["resolved_feign_clients"]), result["bytecode_status"], time.monotonic() - service_started)
    if not service_ids:
        report_progress("java", 0.45, "No hay microservicios para analizar.")
    manifest.source_code_available = any(service["source_roots"] for service in service_results) or request.repository_path is not None

    feign_edges, unresolved_feign = _resolve_feign_routes(service_results)
    feign_exchanges = _link_feign_contracts(
        correlate_feign_exchanges(dynatrace_records), service_results, catalog
    )
    try:
        resolve_logs(dynatrace_records, log_messages, observed_components, service_results,
                     route_matches, request.environment, log_sites, feign_exchanges)
    finally:
        if log_messages is not None:
            log_messages.clear()
        log_sites.clear()
    report = correlation_report(dynatrace_records, feign_exchanges)
    correlations = _trace_correlations(har_exchanges, trace_groups)
    LOG.info("Correlación preparada: traces=%d, rutas=%d, intercambios_feign=%d", len(trace_groups), len(route_matches), len(feign_exchanges))
    payload = {
        "case": manifest.model_dump(mode="json"),
        "body_value_policy": body_value_policy,
        "summary": {
            "dynatrace_records": len(dynatrace_records),
            "java_logs_correlated": sum(row.event.get("java_log", {}).get("status") == "CORRELATED"
                                        for row in dynatrace_records),
            "trace_groups": len(trace_groups),
            "unique_spans": len({record.span_id for record in dynatrace_records if record.span_id}),
            "har_exchanges": len(har_exchanges),
            "dynatrace_http_observations": len(dynatrace_http_observations),
            "service_count": len(service_results),
            "observed_components": len(observed_components),
            "unresolved_components": sum(item["service_id"] is None for item in observed_components),
            "records_without_component": sum(not (record.service or "").strip() for record in dynatrace_records),
            "missing_environment_services": len(missing_environments),
            "missing_repository_services": len(missing_repositories),
            "unstable_source_services": sum(service["source_snapshot_status"] != "VERIFIED" for service in service_results),
            "route_matches": len(route_matches),
            "feign_requests": event_counts["feign_request"],
            "feign_bodies": event_counts["feign_body"],
            "feign_exchanges": len(feign_exchanges),
            "feign_exchanges_with_response": sum(
                exchange["response"]["http_status"] is not None for exchange in feign_exchanges
            ),
            "feign_exchanges_with_contract": sum(
                exchange["contract_status"] == "CODE_CONFIRMED" for exchange in feign_exchanges
            ),
            "feign_request_bodies_with_shape": sum(
                bool(exchange["request"]["body_fields"]) for exchange in feign_exchanges
            ),
            "feign_response_bodies_with_shape": sum(
                bool(exchange["response"]["body_fields"]) for exchange in feign_exchanges
            ),
            "feign_request_observed_values": sum(
                len(exchange["request"]["body_observed_values"]) for exchange in feign_exchanges
            ),
            "feign_response_observed_values": sum(
                len(exchange["response"]["body_observed_values"]) for exchange in feign_exchanges
            ),
            "sql_operations": event_counts["sql_operation"],
            "sql_table_references": sql_table_references,
            "sql_structures_parsed": sum(
                record.event.get("kind") == "sql_operation" and record.event.get("sql_structure", {}).get("status") == "PARSED"
                for record in dynatrace_records
            ),
            "sql_structures_unparsed": sum(
                record.event.get("kind") == "sql_operation" and record.event.get("sql_structure", {}).get("status") != "PARSED"
                for record in dynatrace_records
            ),
            "messaging_events": event_counts["messaging"],
            "soap_events": event_counts["soap_exchange"],
        },
        "har_exchanges": [exchange.model_dump(mode="json") for exchange in har_exchanges],
        "dynatrace_http_observations": dynatrace_http_observations,
        "dynatrace_traces": [
            {"trace_id": trace_id, "record_count": len(records), "records": [record.evidence_payload(1000) for record in records]}
            for trace_id, records in trace_groups.items()
        ],
        "correlation_summary": report["summary"],
        "trace_correlations": correlations,
        "observed_components": observed_components,
        "missing_environment_services": missing_environments,
        "missing_repository_services": missing_repositories,
        "sql_observations": [
            {"source_file": record.source_file, "source_row": record.source_row,
             "trace_id": record.trace_id, "span_id": record.span_id, "component": record.service,
             "event": record.event}
            for record in dynatrace_records if record.event.get("kind") == "sql_operation"
        ],
        "messaging_observations": [
            {"source_file": record.source_file, "source_row": record.source_row,
             "trace_id": record.trace_id, "span_id": record.span_id, "component": record.service,
             "event": record.event}
            for record in dynatrace_records if record.event.get("kind") == "messaging"
        ],
        "services": service_results,
        "route_matches": route_matches,
        "feign_edges": feign_edges,
        "static_interactions": analyze_interactions(service_results, catalog, request.environment),
        "feign_exchanges": feign_exchanges,
        "unresolved_feign": unresolved_feign,
    }
    LOG.debug("Observaciones: SQL=%d, SQL_sin_estructura=%d, mensajería=%d, SOAP=%d", payload["summary"]["sql_operations"], payload["summary"]["sql_structures_unparsed"], payload["summary"]["messaging_events"], payload["summary"]["soap_events"])
    if payload["summary"]["sql_structures_unparsed"]:
        LOG.warning("Hay %d consultas SQL sin estructura parseada", payload["summary"]["sql_structures_unparsed"])
    selected_format, serialized, sizes = serialize_evidence(payload, evidence_format)
    LOG.debug("Evidencia serializada: formato=%s, bytes=%d", selected_format, sizes[selected_format])
    evidence_path = case_dir / f"evidence.{selected_format}"
    evidence_path.write_text(serialized + ("\n" if selected_format == "json" else ""), encoding="utf-8")
    (case_dir / "correlation-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    context_path = case_dir / "context.md"
    context_path.write_text(_markdown_context(manifest, payload), encoding="utf-8")
    manifest.state = "EVIDENCE_PREPARED"
    manifest.artifacts = {
        "correlation": "correlation-report.json",
        "evidence": evidence_path.name,
        "context": context_path.name,
        "evidence_format": selected_format,
        "body_value_policy": body_value_policy,
        "json_bytes": str(sizes["json"]),
        "toon_bytes": str(sizes["toon"]),
    }
    project_context = catalog_path.parent.parent / "context/project.md"
    if catalog_path == catalog_file() and project_context.is_file():
        (case_dir / "project-context.md").write_bytes(project_context.read_bytes())
        manifest.artifacts["project_context"] = "project-context.md"
    manifest.summary = {key: value for key, value in payload["summary"].items()}
    if manifest.summary["unresolved_components"]:
        names = [c["component"] for c in observed_components if c["service_id"] is None
                 and re.fullmatch(r"[\w.-]{1,64}", c["component"])]
        manifest.summary["unresolved_component_names"] = ", ".join(names[:5])
    (case_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    LOG.info("Evidencia base preparada: caso=%s", manifest.case_id)
    report_progress("evidence", 0.50, "Evidencia preparada; iniciando consultas del grafo…")
    unstable_sources = [service["service_id"] for service in service_results if service["source_snapshot_status"] != "VERIFIED"]
    graph_service_ids = [service_id for service_id in service_ids if service_id not in missing_repositories and service_id not in unstable_sources]
    if graph_service_ids:
        LOG.info("Iniciando Code-Graph-RAG para %d servicios", len(graph_service_ids))
        if on_graph_start:
            on_graph_start(case_dir)
        try:
            graph = enrich_case_with_graph(
                case_dir,
                graph_service_ids,
                catalog_path,
                Path(__file__).resolve().parents[3],
                java_frontend,
                lambda update: report_progress(
                    "graph", 0.50 + 0.45 * update["fraction"], update["message"]
                ),
            )
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            LOG.error("No se pudo completar Code-Graph-RAG: tipo=%s", type(error).__name__)
            graph = GraphResult("FAILED", f"No se pudo completar Code-Graph-RAG ({type(error).__name__}).")
        if (missing_repositories or unstable_sources) and graph.status == "READY":
            graph = GraphResult("PARTIAL", graph.message + " Algunos repositorios no están disponibles o cambiaron durante el análisis.")
    elif missing_repositories or unstable_sources:
        graph = GraphResult("PARTIAL", "Los repositorios detectados no están disponibles o cambiaron durante el análisis.")
    else:
        graph = GraphResult("SKIPPED", "No hay servicios resueltos para Code-Graph-RAG.")
    report_progress("finalizing", 0.97, "Guardando resumen y estado del caso…")
    manifest.summary["graph_status"] = graph.status
    manifest.summary["graph_message"] = graph.message
    manifest.summary["graph_severity"] = graph.severity or ("WARNING" if graph.status in {"PARTIAL", "FAILED", "UNAVAILABLE"} else "INFO")
    if (case_dir / "graph-context.toon").is_file():
        manifest.artifacts["graph_context"] = "graph-context.toon"
    (case_dir / "manifest.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    with context_path.open("a", encoding="utf-8") as context:
        context.write(f"\n## Code-Graph-RAG\n\n- Estado: `{graph.status}`. {graph.message}\n")
    LOG.info("Caso finalizado: caso=%s, grafo=%s, duración=%.2fs", manifest.case_id, graph.status, time.monotonic() - started)
    if prepare_v2:
        from .review.workspace import prepare_case
        report_progress("modeling", 0.99, "Preparando evidencia y colaboración BPMN v2…")
        prepare_case(case_dir, request, payload, manifest)
    report_progress("complete", 1.0, "Análisis completado.")
    return manifest, case_dir