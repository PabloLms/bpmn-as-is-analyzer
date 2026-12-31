from __future__ import annotations

import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SOURCE_SCAN_EXCLUSIONS = {".git", ".idea", ".gradle", ".venv", "target", "build", "out", "node_modules"}


def _reject_blank(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        raise ValueError("Value must not be blank")
    return value


def _reject_blank_paths(value: object) -> object:
    if isinstance(value, list):
        for item in value:
            _reject_blank(item)
    return value


def _discover_java_source_roots(repository: Path) -> list[Path]:
    roots = []
    for current, directory_names, _ in os.walk(repository):
        directory_names[:] = [
            name for name in directory_names
            if name.casefold() not in SOURCE_SCAN_EXCLUSIONS and not name.casefold().endswith(".worktrees")
        ]
        current_path = Path(current)
        if current_path.parts[-3:] == ("src", "main", "java") and any(current_path.rglob("*.java")):
            roots.append(current_path.relative_to(repository))
    return sorted(roots, key=lambda path: path.as_posix().casefold())


class EnvironmentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profiles: list[str] = Field(default_factory=list)
    config_files: list[Path] = Field(default_factory=list)
    classpath_entries: list[Path] = Field(default_factory=list)
    classpath_file: Path | None = None
    configuration_repository_id: str | None = None
    feign_overrides: dict[str, str] = Field(default_factory=dict)

    _validate_paths = field_validator("config_files", "classpath_entries", mode="before")(_reject_blank_paths)
    _validate_classpath_file = field_validator("classpath_file", mode="before")(_reject_blank)


class MicroserviceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str
    display_name: str
    description: str = ""
    java_version: int | None = Field(default=None, ge=1)
    aliases: list[str] = Field(default_factory=list)
    repository_path: Path
    source_roots: list[Path] = Field(default_factory=lambda: [Path("src/main/java")])
    bytecode_roots: list[Path] = Field(default_factory=lambda: [Path("target/classes")])
    environments: dict[str, EnvironmentConfig] = Field(default_factory=dict)

    _validate_required = field_validator("service_id", "display_name", "repository_path", mode="before")(_reject_blank)
    _validate_roots = field_validator("source_roots", "bytecode_roots", mode="before")(_reject_blank_paths)


class ConfigurationRepository(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_id: str
    environment: str
    repository_path: Path

    _validate_required = field_validator("repository_id", "environment", "repository_path", mode="before")(_reject_blank)


class MicroserviceCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    services: list[MicroserviceConfig] = Field(default_factory=list)
    configuration_repositories: list[ConfigurationRepository] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_service_ids_and_feign_targets(self) -> MicroserviceCatalog:
        service_ids = [service.service_id for service in self.services]
        if len(set(service_ids)) != len(service_ids):
            raise ValueError("Microservice service_id values must be unique")
        known = set(service_ids)
        config_repositories = {repo.repository_id: repo for repo in self.configuration_repositories}
        if len(config_repositories) != len(self.configuration_repositories):
            raise ValueError("Configuration repository IDs must be unique")
        for service in self.services:
            for environment_name, environment in service.environments.items():
                unknown = set(environment.feign_overrides.values()) - known
                if unknown:
                    raise ValueError(f"Unknown Feign target service IDs: {', '.join(sorted(unknown))}")
                if environment.configuration_repository_id:
                    config_repo = config_repositories.get(environment.configuration_repository_id)
                    if config_repo is None:
                        raise ValueError(
                            f"Unknown configuration repository ID: {environment.configuration_repository_id}"
                        )
                    if config_repo.environment != environment_name:
                        raise ValueError(
                            f"Configuration repository {config_repo.repository_id} belongs to {config_repo.environment}, "
                            f"not {environment_name}"
                        )
        return self
def load_catalog(path: Path) -> MicroserviceCatalog:
    catalog_path = path.expanduser().resolve()
    if not catalog_path.is_file():
        raise FileNotFoundError(f"Microservice catalog does not exist: {catalog_path}")
    raw = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    # Read older catalogs without carrying Git settings into the analysis.
    if isinstance(raw, dict) and isinstance(raw.get("configuration_repositories"), list):
        for item in raw["configuration_repositories"]:
            if isinstance(item, dict):
                item.pop("target_branch", None)
    catalog = MicroserviceCatalog.model_validate(raw)
    for repository in catalog.configuration_repositories:
        path = repository.repository_path
        repository.repository_path = (catalog_path.parent / path).resolve() if not path.is_absolute() else path.resolve()
    for service in catalog.services:
        repository = service.repository_path
        service.repository_path = (catalog_path.parent / repository).resolve() if not repository.is_absolute() else repository.resolve()
        service.source_roots = [
            ((service.repository_path / item).resolve() if not item.is_absolute() else item.resolve())
            for item in service.source_roots
        ]
        service.bytecode_roots = [
            ((service.repository_path / item).resolve() if not item.is_absolute() else item.resolve())
            for item in service.bytecode_roots
        ]
        default_root = (service.repository_path / "src" / "main" / "java").resolve()
        if service.source_roots in ([Path("src/main/java")], [default_root]):
            discovered_roots = _discover_java_source_roots(service.repository_path)
            if discovered_roots:
                service.source_roots = [(service.repository_path / item).resolve() for item in discovered_roots]
        for environment in service.environments.values():
            environment.config_files = [
                ((service.repository_path / item).resolve() if not item.is_absolute() else item.resolve())
                for item in environment.config_files
            ]
            environment.classpath_entries = [
                ((service.repository_path / item).resolve() if not item.is_absolute() else item.resolve())
                for item in environment.classpath_entries
            ]
            if environment.classpath_file is not None:
                item = environment.classpath_file
                environment.classpath_file = (service.repository_path / item).resolve() if not item.is_absolute() else item.resolve()
    return catalog


def service_prefix() -> str:
    return os.getenv("AS_IS_SERVICE_PREFIX", "").strip().casefold()


def discover_workspace_catalog(workspace_root: Path) -> MicroserviceCatalog:
    """Discover direct Git repositories; config repos are separate from services."""
    root = workspace_root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Workspace root is not a directory: {root}")
    services = []
    config_repositories = []
    config_prefix = (os.getenv("AS_IS_CONFIG_PREFIX") or "").strip().casefold() or "config-"
    prefix = service_prefix()
    for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if not path.is_dir() or path.name.startswith("."):
            continue
        git_marker = path / ".git"
        if not git_marker.exists() or path.name.endswith(".worktrees"):
            continue
        name = path.name.casefold()
        if name.startswith(config_prefix):
            environment = name.removeprefix(config_prefix)
            if not environment:
                continue
            config_repositories.append(ConfigurationRepository(
                repository_id=path.name,
                environment=environment,
                repository_path=path.resolve(),
            ))
            continue
        service_id = path.name
        roots = _discover_java_source_roots(path)
        alias = name.removeprefix(prefix) if prefix and name.startswith(prefix) else ""
        if not alias and not roots and not (path / "pom.xml").is_file():
            continue
        aliases = [alias] if alias else []
        services.append(MicroserviceConfig(
            service_id=service_id,
            display_name=service_id,
            aliases=aliases,
            repository_path=path.resolve(),
            source_roots=roots or [Path("src/main/java")],
        ))
    # Config repositories may sort before or after service repos; ensure every service sees all environments.
    for service in services:
        for repository in config_repositories:
            service.environments.setdefault(repository.environment, EnvironmentConfig(
                profiles=[repository.environment],
                configuration_repository_id=repository.repository_id,
            ))
    return MicroserviceCatalog(services=services, configuration_repositories=config_repositories)


def merge_discovered_catalog(existing: MicroserviceCatalog, discovered: MicroserviceCatalog) -> MicroserviceCatalog:
    existing_services = {service.service_id: service for service in existing.services}
    merged_services = []
    for found in discovered.services:
        saved = existing_services.get(found.service_id)
        if saved:
            saved.repository_path = found.repository_path
            default_root = (saved.repository_path / "src" / "main" / "java").resolve()
            if (
                saved.source_roots in ([Path("src/main/java")], [default_root])
                and found.source_roots != [Path("src/main/java")]
            ):
                saved.source_roots = found.source_roots
            for environment_name, environment in found.environments.items():
                saved.environments.setdefault(environment_name, environment)
            merged_services.append(saved)
        else:
            merged_services.append(found)
    discovered_service_ids = {service.service_id for service in discovered.services}
    merged_services.extend(
        service for service in existing.services if service.service_id not in discovered_service_ids
    )

    existing_config = {repo.repository_id: repo for repo in existing.configuration_repositories}
    merged_config = []
    for found in discovered.configuration_repositories:
        saved = existing_config.get(found.repository_id)
        if saved:
            saved.repository_path = found.repository_path
            saved.environment = found.environment
            merged_config.append(saved)
        else:
            merged_config.append(found)
    discovered_config_ids = {repo.repository_id for repo in discovered.configuration_repositories}
    merged_config.extend(
        repo for repo in existing.configuration_repositories if repo.repository_id not in discovered_config_ids
    )

    # Reconnect newly discovered config repositories to every discovered service without replacing custom settings.
    config_by_environment = {repo.environment: repo for repo in merged_config}
    for service in merged_services:
        for environment_name, repository in config_by_environment.items():
            environment = service.environments.get(environment_name)
            if environment is None:
                service.environments[environment_name] = EnvironmentConfig(
                    profiles=[environment_name],
                    configuration_repository_id=repository.repository_id,
                )
            else:
                if not environment.profiles:
                    environment.profiles = [environment_name]
                if not environment.configuration_repository_id:
                    environment.configuration_repository_id = repository.repository_id
    return MicroserviceCatalog(services=merged_services, configuration_repositories=merged_config)


def save_catalog(catalog: MicroserviceCatalog, path: Path) -> None:
    catalog_path = path.expanduser().resolve()
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    data = catalog.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
    for service, saved in zip(catalog.services, data.get("services", [])):
        for field in ("source_roots", "bytecode_roots"):
            if field not in saved:
                continue
            roots = getattr(service, field)
            saved[field] = [
                str(root.relative_to(service.repository_path))
                if root.is_absolute() and service.repository_path.is_absolute() and root.is_relative_to(service.repository_path)
                else str(root)
                for root in roots
            ]
    catalog_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def normalize_service_config_name(value: str, environment: str | None = None) -> str:
    name = Path(value).stem.casefold()
    if environment:
        name = re.sub(rf"[-_.]?{re.escape(environment.casefold())}$", "", name)
    name = name.removeprefix(service_prefix())
    name = re.sub(r"[-_.]?boot(?=$|[-_.])", "", name)
    return re.sub(r"[^a-z0-9]", "", name)


def configuration_files_for(
    service: MicroserviceConfig,
    catalog: MicroserviceCatalog,
    environment_name: str,
) -> list[Path]:
    environment = service.environments.get(environment_name)
    if environment is None:
        return []
    selected = [path for path in environment.config_files if path.is_file()]
    if not environment.configuration_repository_id:
        return selected
    repository = next((
        item for item in catalog.configuration_repositories
        if item.repository_id == environment.configuration_repository_id
        and item.environment == environment_name
    ), None)
    if repository is None or not repository.repository_path.is_dir():
        return selected
    aliases = {service.service_id, service.display_name, *service.aliases}
    expected = {normalize_service_config_name(alias, environment_name) for alias in aliases}
    suffixes = {".yaml", ".yml", ".properties"}
    matches = [
        path for path in repository.repository_path.iterdir()
        if path.is_file()
        and path.suffix.casefold() in suffixes
        and normalize_service_config_name(path.name, environment_name) in expected
    ]
    return list(dict.fromkeys([*selected, *sorted(matches, key=lambda path: path.name.casefold())]))
