from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

import yaml

from as_is_analyzer.microservice_catalog import (
    MicroserviceCatalog,
    MicroserviceConfig,
    configuration_files_for,
    service_prefix,
)


PLACEHOLDER = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")
PROPERTY_LINE = re.compile(r"^\s*([^#!:=\s]+)\s*[=:]\s*(.*?)\s*$")


def _flatten(prefix: str, value, destination: dict[str, str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            _flatten(name, item, destination)
    elif prefix == "spring.profiles.active" and isinstance(value, list):
        destination[prefix] = ",".join(str(item) for item in value)
    elif isinstance(value, (str, int, float, bool)):
        destination[prefix] = str(value)


def _load_environment_properties(
    service: MicroserviceConfig,
    environment_name: str,
    catalog: MicroserviceCatalog,
) -> tuple[dict[str, str], list[Path], dict[str, Path]]:
    environment = service.environments.get(environment_name)
    if environment is None:
        return {}, [], {}
    properties: dict[str, str] = {}
    loaded_files = []
    property_sources: dict[str, Path] = {}
    for path in configuration_files_for(service, catalog, environment_name):
        loaded_files.append(path)
        file_properties: dict[str, str] = {}
        if path.suffix.casefold() in {".yml", ".yaml", ".json"}:
            try:
                values = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                continue
            if isinstance(values, dict):
                _flatten("", values, file_properties)
        elif path.suffix.casefold() == ".properties":
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                match = PROPERTY_LINE.match(line)
                if match:
                    file_properties[match.group(1)] = match.group(2)
        properties.update(file_properties)
        property_sources.update({key: path for key in file_properties})
    return properties, loaded_files, property_sources


def _resolve_expression(value: str | None, properties: dict[str, str]) -> tuple[str | None, str | None, bool]:
    if not value:
        return None, None, False
    match = PLACEHOLDER.fullmatch(value.strip())
    if not match:
        return value, None, True
    property_name, default = match.groups()
    resolved = properties.get(property_name, default)
    return resolved, property_name, resolved is not None


def _safe_url_location(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
    except ValueError:
        return "configured-value-invalid"
    if not parsed.scheme or not hostname:
        return "configured-value-present"
    return f"{parsed.scheme}://{hostname}{parsed.path.split('?')[0]}"


def _safe_route_path(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value)
    path = parsed.path if parsed.scheme else value.split("?", 1)[0]
    return "/" + path.strip("/") if path.strip("/") else "/"


def _configured_hostname_candidates(value: str | None, catalog: MicroserviceCatalog) -> list[str]:
    if not value:
        return []
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").casefold().rstrip(".")
    except ValueError:
        return []
    if parsed.scheme.casefold() not in {"http", "https"} or not host:
        return []
    if "." in host:
        if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)?\.svc(?:\.cluster\.local)?", host):
            host = host.split(".", 1)[0]
        else:
            return []
    host = host.removesuffix("-boot")
    prefix = service_prefix()
    host_keys = {host, host.removeprefix(prefix)} - {""}
    matches = set()
    for service in catalog.services:
        for value in (service.service_id, service.display_name, *service.aliases):
            key = value.strip().casefold().removesuffix("-boot")
            if key and {key, key.removeprefix(prefix)} & host_keys:
                matches.add(service.service_id)
    return sorted(matches)


def resolve_feign_clients(
    source_service_id: str,
    environment_name: str,
    clients: list[dict],
    catalog: MicroserviceCatalog,
) -> list[dict]:
    services = {service.service_id: service for service in catalog.services}
    source = services.get(source_service_id)
    if source is None:
        raise ValueError(f"Unknown source service ID: {source_service_id}")
    env = source.environments.get(environment_name)
    properties, loaded_files, property_sources = _load_environment_properties(source, environment_name, catalog)

    def file_reference(path: Path) -> str:
        roots = [source.repository_path, *(repo.repository_path for repo in catalog.configuration_repositories)]
        for root in roots:
            try:
                return path.relative_to(root).as_posix()
            except ValueError:
                continue
        return path.as_posix()

    file_refs = [file_reference(path) for path in loaded_files]
    resolved_clients = []

    for client in clients:
        names = [client.get("context_id"), client.get("client_name")]
        override_target = None
        if env:
            override_target = next((env.feign_overrides[name] for name in names if name and name in env.feign_overrides), None)

        raw_name = client.get("client_name")
        effective_name, name_property, name_resolved = _resolve_expression(raw_name, properties)
        effective_url, url_property, url_resolved = _resolve_expression(client.get("url_expression"), properties)
        resolved_endpoints = []
        dynamic_methods = []
        for method in client.get("methods", []):
            if re.search(r"\b(?:java\.net\.)?URI\s+\w+", method.get("parameters") or ""):
                dynamic_methods.append(method["id"])
                continue
            for endpoint in method.get("endpoints", []):
                effective_path, path_property, path_resolved = _resolve_expression(endpoint.get("path"), properties)
                resolved_endpoints.append({
                    "method_id": method.get("id"),
                    "http_method": endpoint.get("method"),
                    "path": _safe_route_path(effective_path) if path_resolved else None,
                    "path_property": path_property,
                    "path_resolved": path_resolved,
                    "source": method.get("source"),
                    "line": method.get("line"),
                })
        target_service = services.get(override_target) if override_target else None
        resolution = "environment_override" if target_service else "unresolved"
        evidence_status = "USER_CONFIRMED" if target_service else "UNKNOWN"

        name_candidates = []
        if effective_name:
            target_key = effective_name.casefold()
            name_candidates = sorted({
                service.service_id for service in catalog.services
                if target_key in {service.service_id.casefold(), service.display_name.casefold(), *(alias.casefold() for alias in service.aliases)}
            })
        host_candidates = _configured_hostname_candidates(effective_url, catalog) if url_resolved else []
        resolution_conflict = (
            "OVERRIDE_HOST_CONFLICT" if target_service and host_candidates and target_service.service_id not in host_candidates else None
        )
        if target_service is None:
            if len(host_candidates) > 1:
                resolution = "ambiguous_configured_hostname"
            elif len(host_candidates) == 1 and len(name_candidates) == 1 and host_candidates != name_candidates:
                resolution = "conflicting_name_and_hostname"
            elif len(host_candidates) == 1:
                target_service = services[host_candidates[0]]
                resolution = "configured_hostname"
                evidence_status = "CODE_CONFIRMED"
            elif len(name_candidates) == 1:
                target_service = services[name_candidates[0]]
                resolution = "environment_property" if name_property else "catalog_alias"
                evidence_status = "CODE_CONFIRMED"
            elif len(name_candidates) > 1:
                resolution = "ambiguous_catalog_alias"

        if target_service is None and resolution == "unresolved" and effective_url and url_resolved:
            resolution = "configured_url_unmapped"
            evidence_status = "CODE_CONFIRMED"

        alternatives = []
        alternative_names = dict.fromkeys(name for name in (client.get("context_id"), effective_name) if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]+", name))
        for name in alternative_names:
            property_name = f"rest.clients.{name}.config.url"
            if property_name == url_property or property_name not in properties:
                continue
            alternative_url, _, alternative_resolved = _resolve_expression(properties[property_name], properties)
            if not alternative_resolved or not alternative_url:
                continue
            alternatives.append({
                "property": property_name,
                "config_source": file_reference(property_sources[property_name]),
                "url_location": _safe_url_location(alternative_url),
                "hostname_candidates": _configured_hostname_candidates(alternative_url, catalog),
                "usage_status": "UNCONFIRMED",
            })

        if dynamic_methods and not resolved_endpoints:
            target_service = None
            resolution = "dynamic_uri"
            evidence_status = "UNKNOWN"
        resolved_clients.append({
            "dynamic_method_ids": dynamic_methods,
            "source_service_id": source_service_id,
            "environment": environment_name,
            "client_name": raw_name,
            "context_id": client.get("context_id"),
            "interface": client.get("interface"),
            "qualified_interface": client.get("qualified_interface"),
            "target_service_id": target_service.service_id if target_service else None,
            "name_candidates": name_candidates,
            "hostname_candidates": host_candidates,
            "resolution_conflict": resolution_conflict,
            "configured_alternatives": alternatives,
            "resolution": resolution,
            "url_location": _safe_url_location(effective_url) if url_resolved else None,
            "url_property": url_property,
            "url_config_source": file_reference(property_sources[url_property]) if url_property in property_sources else None,
            "name_property": name_property,
            "endpoints": resolved_endpoints,
            "config_sources": file_refs,
            "source": client.get("source"),
            "line": client.get("line"),
            "evidence_status": evidence_status,
        })
    return resolved_clients