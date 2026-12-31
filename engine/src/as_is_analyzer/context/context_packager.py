from __future__ import annotations

from pathlib import Path


def package_context(knowledge_root: Path, index: dict, entity_ids: list[str], max_chars: int) -> dict:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    by_id = {entity["id"]: entity for entity in index.get("entities", [])}
    documents = []
    consulted = []
    used = 0
    for entity_id in entity_ids:
        entity = by_id.get(entity_id)
        if not entity:
            continue
        directory = Path(entity.get("location", ""))
        if not directory.is_absolute():
            directory = Path.cwd() / directory
        candidates = sorted(directory.glob("*.md")) + sorted(directory.glob("evidence-index.yaml"))
        for path in candidates:
            remaining = max_chars - used
            if remaining <= 0:
                break
            content = path.read_text(encoding="utf-8", errors="replace")
            excerpt = content[:remaining]
            relative = path.as_posix()
            documents.append({"path": relative, "content": excerpt, "entity_id": entity_id})
            consulted.append(relative)
            used += len(excerpt)
            if len(excerpt) < len(content):
                break
        if used >= max_chars:
            break
    return {
        "entity_ids": entity_ids,
        "documents": documents,
        "consulted_documents": consulted,
        "truncated": used >= max_chars,
        "characters": used,
    }