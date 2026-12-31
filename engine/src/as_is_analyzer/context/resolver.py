from __future__ import annotations

from pathlib import Path

from as_is_analyzer.context.context_index import load_context_index
from as_is_analyzer.context.context_packager import package_context
from as_is_analyzer.context.context_selector import select_entity_ids


def build_context(knowledge_root: Path, target: str | None = None, max_chars: int = 20_000,
                  *, preview_legacy=False, **scope) -> dict:
    """Retrieve direct and explicitly related knowledge for one target."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    from .knowledge import DATABASE, resolve

    root = knowledge_root.resolve()
    if scope or (not preview_legacy and (root / DATABASE).is_file()):
        if target:
            scope.setdefault("service", target)
        return resolve(root, max_chars=max_chars, **scope)
    if not target or not target.strip():
        raise ValueError("A context target is required")
    if not root.exists():
        return {"target": target, "entity_ids": [], "documents": [], "consulted_documents": [], "truncated": False, "characters": 0}
    index = load_context_index(root)
    entity_ids = select_entity_ids(index, target)
    pack = package_context(root, index, entity_ids, max_chars)
    if entity_ids:
        return {"target": target, **pack}

    # Compatibility path for pre-catalog documents; it remains exact-target and bounded.
    documents = []
    used = 0
    for path in sorted(root.rglob("*.md")) + sorted(root.rglob("evidence-index.yaml")):
        content = path.read_text(encoding="utf-8", errors="replace")
        if target.casefold() not in path.as_posix().casefold() and target.casefold() not in content.casefold():
            continue
        excerpt = content[: max_chars - used]
        documents.append({"path": path.relative_to(root).as_posix(), "content": excerpt})
        used += len(excerpt)
        if len(excerpt) < len(content) or used >= max_chars:
            break
    return {
        "target": target,
        "entity_ids": [],
        "documents": documents,
        "consulted_documents": [item["path"] for item in documents],
        "truncated": used >= max_chars,
        "characters": used,
    }
