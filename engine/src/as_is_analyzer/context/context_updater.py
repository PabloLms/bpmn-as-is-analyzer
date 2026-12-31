from __future__ import annotations

from pathlib import Path

from as_is_analyzer.artifact_catalog.catalog import KnowledgeEntity, register_entity


def update_entity(knowledge_root: Path, entity: KnowledgeEntity) -> KnowledgeEntity:
    """Persist a selected entity through the catalog's alias and history rules."""
    saved, _ = register_entity(
        knowledge_root,
        entity.type,
        entity.name,
        entity.description,
        entity.aliases,
        entity.evidence,
    )
    return saved