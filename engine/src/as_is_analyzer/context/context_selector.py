from __future__ import annotations


def select_entity_ids(index: dict, target: str, max_hops: int = 1) -> list[str]:
    if max_hops < 0:
        raise ValueError("max_hops cannot be negative")
    normalized_target = target.strip().casefold()
    if not normalized_target:
        raise ValueError("Context target cannot be empty")
    direct = set()
    for entity in index.get("entities", []):
        identifiers = [entity.get("id", ""), entity.get("name", ""), *entity.get("aliases", [])]
        if any(str(value).casefold() == normalized_target for value in identifiers):
            direct.add(entity["id"])
    selected = set(direct)
    frontier = set(direct)
    for _ in range(max_hops):
        adjacent = set()
        for relation in index.get("relationships", []):
            source, target_id = relation.get("source_id"), relation.get("target_id")
            if source in frontier:
                adjacent.add(target_id)
            if target_id in frontier:
                adjacent.add(source)
        adjacent -= selected
        selected.update(adjacent)
        frontier = adjacent
        if not frontier:
            break
    return sorted(selected)