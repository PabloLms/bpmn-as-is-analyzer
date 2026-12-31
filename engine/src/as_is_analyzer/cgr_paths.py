from __future__ import annotations

import hashlib
import os
from pathlib import Path

if __package__:
    from .locations import project_dir
else:
    from locations import project_dir


def graph_root() -> Path:
    return Path(os.getenv("CGR_WORK_ROOT") or project_dir() / "indices").expanduser().resolve()


def graph_workspace(root: Path, case_id: str) -> Path:
    digest = hashlib.sha256(case_id.encode("utf-8")).hexdigest()[:16]
    return root / f"c-{digest}"