from __future__ import annotations

from pathlib import Path

import yaml


def load_context_index(knowledge_root: Path) -> dict:
    entities_path = knowledge_root / "index" / "entities.yaml"
    relationships_path = knowledge_root / "relationships" / "relationships.yaml"
    entities_data = yaml.safe_load(entities_path.read_text(encoding="utf-8")) if entities_path.exists() else {}
    relationships_data = yaml.safe_load(relationships_path.read_text(encoding="utf-8")) if relationships_path.exists() else {}
    entities = entities_data.get("entities", []) if isinstance(entities_data, dict) else []
    relationships = relationships_data.get("relationships", []) if isinstance(relationships_data, dict) else []
    return {
        "entities": [item for item in entities if isinstance(item, dict)],
        "relationships": [item for item in relationships if isinstance(item, dict)],
    }