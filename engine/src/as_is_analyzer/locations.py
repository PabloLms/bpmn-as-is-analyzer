"""Project-specific storage outside the analyzer checkout."""
import os
from pathlib import Path


def project_dir() -> Path:
    default = Path.home() / ".local/share/as-is-analyzer/default"
    project = Path(os.getenv("AS_IS_PROJECT_DIR") or default).expanduser().resolve()
    if project.is_relative_to(Path(__file__).resolve().parents[3]):
        raise ValueError("AS_IS_PROJECT_DIR debe estar fuera del repositorio")
    return project


def knowledge_dir() -> Path:
    return project_dir() / "knowledge"


def cases_dir() -> Path:
    return project_dir() / "cases"


def catalog_file() -> Path:
    root = project_dir()
    configured = project_catalog(root)
    previous = root / "microservices.local.yaml"
    return previous if previous.is_file() and not configured.exists() else configured


def project_catalog(root: Path) -> Path:
    return root / "config" / "microservices.yml"
