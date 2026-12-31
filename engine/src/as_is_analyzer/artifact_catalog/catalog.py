from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class KnowledgeEntity(BaseModel):
    id: str
    type: str
    name: str
    description: str | None = None
    owner: str | None = None
    location: str
    aliases: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    knowledge_state: str = "DRAFT"
    version: int = 1
    discovered_at: datetime
    updated_at: datetime


class KnowledgeRelationship(BaseModel):
    id: str
    source_id: str
    target_id: str
    type: str
    evidence: list[str] = Field(default_factory=list)


BUCKETS = {
    "service": "services",
    "flow": "flows",
    "domain": "domains",
    "integration": "integrations",
    "data asset": "data-assets",
}


def _slug(value: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value.casefold())).strip("-")


def _read_yaml(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a YAML mapping in {path}")
    return value


def _write_yaml(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _entity_dir(root: Path, entity_type: str, slug: str) -> Path:
    bucket = BUCKETS.get(entity_type.casefold())
    if bucket:
        return root / bucket / slug
    return root / "entities" / _slug(entity_type) / slug


def _render_profile(entity: KnowledgeEntity) -> str:
    lines = [f"# {entity.name}", "", f"ID estable: `{entity.id}`", f"Tipo: `{entity.type}`", f"Estado del conocimiento: `{entity.knowledge_state}`", ""]
    if entity.description:
        lines.extend(["## Descripción", "", entity.description, ""])
    if entity.evidence:
        lines.extend(["## Evidencias", "", *[f"- `{reference}`" for reference in entity.evidence], ""])
    return "\n".join(lines)


def _render_entity_document(knowledge_root: Path, entity: KnowledgeEntity) -> str:
    kind = entity.type.casefold()
    template_name = "overview.md" if kind == "flow" else "profile.md"
    template_path = knowledge_root.parent / "templates" / "knowledge" / _slug(kind) / template_name
    if template_path.exists():
        source = template_path.read_text(encoding="utf-8")
        values = {
            "entity.name": entity.name,
            "entity.id": entity.id,
            "entity.type": entity.type,
            "entity.knowledge_state": entity.knowledge_state,
            "entity.description": entity.description or "Sin documentar.",
            "entity.discovered_at": entity.discovered_at.isoformat(),
            "entity.updated_at": entity.updated_at.isoformat(),
            "process.activities": "Sin documentar.",
            "process.exceptions": "Sin documentar.",
            "relationships": "Sin documentar.",
            "evidence.references": "\n".join(f"- `{item}`" for item in entity.evidence) or "Sin documentar.",
        }
        return re.sub(
            r"\{\{\s*([^}]+?)\s*\}\}",
            lambda match: values.get(match.group(1).strip(), "Sin documentar."),
            source,
        )
    return _render_profile(entity)


def register_entity(
    knowledge_root: Path,
    entity_type: str,
    name: str,
    description: str | None = None,
    aliases: list[str] | None = None,
    evidence: list[str] | None = None,
) -> tuple[KnowledgeEntity, bool]:
    """Create or update an entity using a stable type/name ID and preserve prior versions."""
    clean_type, clean_name = entity_type.strip(), name.strip()
    slug = _slug(clean_name)
    type_slug = _slug(clean_type)
    if not type_slug or not slug:
        raise ValueError("Entity type and name must contain letters or numbers")
    aliases = [item.strip() for item in (aliases or []) if item.strip()]
    evidence = [item.strip() for item in (evidence or []) if item.strip()]
    now = datetime.now(timezone.utc)
    index_path = knowledge_root / "index" / "entities.yaml"
    index = _read_yaml(index_path, {"version": 1, "entities": []})
    entities = [KnowledgeEntity.model_validate(item) for item in index.get("entities", [])]

    matches = [
        entity for entity in entities
        if entity.type.casefold() == clean_type.casefold()
        and ({entity.name.casefold(), *(alias.casefold() for alias in entity.aliases)}
             & {clean_name.casefold(), *(alias.casefold() for alias in aliases)})
    ]
    if len(matches) > 1:
        raise ValueError("Entity name or aliases match multiple catalog entries")
    match = matches[0] if matches else None
    created = match is None
    if match:
        old = match.model_copy(deep=True)
        matched_alias = clean_name.casefold() in {alias.casefold() for alias in match.aliases}
        canonical_name = match.name if matched_alias else clean_name
        requested_aliases = aliases + ([clean_name] if canonical_name.casefold() != clean_name.casefold() else [])
        updated_aliases = list(dict.fromkeys([*match.aliases, *requested_aliases]))
        updated_evidence = list(dict.fromkeys([*match.evidence, *evidence]))
        updated_description = description.strip() if description and description.strip() else match.description
        changed = (
            updated_aliases != match.aliases
            or updated_evidence != match.evidence
            or updated_description != match.description
            or canonical_name != match.name
        )
        if changed:
            history_path = knowledge_root / "history" / _slug(match.id) / f"v{match.version}-{now.strftime('%Y%m%dT%H%M%S%fZ')}.yaml"
            _write_yaml(history_path, old.model_dump(mode="json"))
            match.name = canonical_name
            match.description = updated_description
            match.aliases = updated_aliases
            match.evidence = updated_evidence
            match.version += 1
            match.updated_at = now
        entity = match
    else:
        entity_id = f"{type_slug}:{slug}"
        if any(item.id == entity_id for item in entities):
            raise ValueError(f"Stable ID collision for {entity_id!r}; provide a distinguishing alias")
        location = _entity_dir(knowledge_root, clean_type, slug).as_posix()
        entity = KnowledgeEntity(
            id=entity_id, type=clean_type, name=clean_name, description=description,
            location=location, aliases=aliases, evidence=evidence,
            discovered_at=now, updated_at=now,
        )
        entities.append(entity)

    entity_dir = Path(entity.location)
    if not entity_dir.is_absolute():
        entity_dir = Path.cwd() / entity_dir
    entity_dir.mkdir(parents=True, exist_ok=True)
    _write_yaml(entity_dir / "metadata.yaml", entity.model_dump(mode="json"))
    if entity.description or entity.evidence:
        profile = entity_dir / ("overview.md" if entity.type.casefold() == "flow" else "profile.md")
        profile.write_text(_render_entity_document(knowledge_root, entity), encoding="utf-8")
    _write_yaml(index_path, {"version": 1, "entities": [item.model_dump(mode="json") for item in entities]})
    return entity, created


def register_relationship(
    knowledge_root: Path,
    source_id: str,
    target_id: str,
    relationship_type: str,
    evidence: list[str] | None = None,
) -> KnowledgeRelationship:
    index_path = knowledge_root / "index" / "entities.yaml"
    index = _read_yaml(index_path, {"version": 1, "entities": []})
    known_ids = {item["id"] for item in index.get("entities", [])}
    if source_id not in known_ids or target_id not in known_ids:
        raise ValueError("Both relationship endpoints must exist in the entity catalog")
    relationship_id = f"{source_id}|{_slug(relationship_type)}|{target_id}"
    relationship = KnowledgeRelationship(
        id=relationship_id, source_id=source_id, target_id=target_id,
        type=relationship_type.strip(), evidence=list(dict.fromkeys(evidence or [])),
    )
    path = knowledge_root / "relationships" / "relationships.yaml"
    data = _read_yaml(path, {"version": 1, "relationships": []})
    current = {item["id"]: item for item in data.get("relationships", [])}
    previous = current.get(relationship.id)
    if previous:
        relationship.evidence = list(dict.fromkeys([*previous.get("evidence", []), *relationship.evidence]))
    current[relationship.id] = relationship.model_dump(mode="json")
    _write_yaml(path, {"version": 1, "relationships": list(current.values())})
    return relationship