from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def encode_toon(value: Any) -> str:
    """Encode structured evidence using the declared toon-format dependency."""
    try:
        from toon_format import encode
    except ImportError as exc:
        raise RuntimeError("TOON output requires dependencies from requirements.txt") from exc
    encoded = encode(value)
    if not isinstance(encoded, str):
        raise TypeError("toon-format encoder must return text")
    return encoded


def serialize_evidence(value: Any, output_format: str = "toon") -> tuple[str, str, dict[str, int]]:
    """Compare minified JSON and TOON by UTF-8 bytes instead of assuming either is smaller."""
    if output_format not in {"auto", "json", "toon"}:
        raise ValueError("output_format must be 'auto', 'json', or 'toon'")
    json_text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    toon_text = encode_toon(value)
    sizes = {"json": len(json_text.encode("utf-8")), "toon": len(toon_text.encode("utf-8"))}
    selected = min(sizes, key=sizes.get) if output_format == "auto" else output_format
    text = json_text if selected == "json" else toon_text
    return selected, text, sizes


def decode_toon(text: str) -> Any:
    try:
        from toon_format import decode
    except ImportError as exc:
        raise RuntimeError("TOON input requires dependencies from requirements.txt") from exc
    return decode(text)


def read_model_payload(path: Path) -> dict:
    return parse_model_payload(path.read_text(encoding="utf-8"), path.suffix)


def parse_model_payload(text: str, suffix: str) -> dict:
    payload = decode_toon(text) if suffix.casefold() == ".toon" else json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Expected a process model object")
    return payload


def load_process_model(path: Path):
    from as_is_analyzer.models.process import ProcessModel

    return ProcessModel.model_validate(read_model_payload(path))


def dump_process_model(model, path: Path) -> str:
    payload = model.model_dump(mode="json")
    if path.suffix.casefold() == ".toon":
        return encode_toon(payload)
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
