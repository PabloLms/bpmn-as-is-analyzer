"""Open an external project without inspecting or changing Git state."""
import os
from pathlib import Path

from .locations import project_catalog
from .microservice_catalog import MicroserviceCatalog, load_catalog

CHECKOUT = Path(__file__).resolve().parents[3]
TEMPLATE = CHECKOUT / "config/microservices.example.yaml"


def external_folder(directory: Path) -> Path:
    root = directory.expanduser().resolve(strict=True)
    if not root.is_dir() or root.is_relative_to(CHECKOUT):
        raise ValueError("Selecciona una carpeta de proyecto fuera del repositorio.")
    return root


def prepare_catalog(directory: Path) -> Path:
    root = external_folder(directory)
    catalog = project_catalog(root)
    if not catalog.resolve().is_relative_to(root):
        raise ValueError("El catálogo debe estar dentro de la carpeta del proyecto.")
    if not catalog.exists():
        catalog.parent.mkdir(parents=True, exist_ok=True)
        with catalog.open("x", encoding="utf-8") as stream:
            stream.write(TEMPLATE.read_text(encoding="utf-8"))
    return catalog


def project_services(path: Path) -> MicroserviceCatalog:
    catalog = load_catalog(path)
    if catalog.version != 1:
        raise ValueError("El catálogo requiere version: 1.")
    if not catalog.services:
        raise ValueError("Añade al menos un microservicio al catálogo.")
    for repo in catalog.configuration_repositories:
        if not repo.repository_path.is_dir():
            raise ValueError(f"Configuración de {repo.environment} ausente: {repo.repository_path}")
    for service in catalog.services:
        if not service.service_id.strip() or not service.display_name.strip():
            raise ValueError("Cada servicio requiere identificador y nombre.")
        if not service.repository_path.is_dir():
            raise ValueError(f"Repositorio de {service.service_id} ausente: {service.repository_path}")
        if not service.source_roots or any(not item.is_dir() for item in service.source_roots):
            raise ValueError(f"Comprueba las raíces Java de {service.service_id}: {service.source_roots}")
        if not service.environments:
            raise ValueError(f"Configura un entorno para {service.service_id}.")
        for name, env in service.environments.items():
            if not name.strip():
                raise ValueError(f"Entorno vacío en {service.service_id}")
            if env.classpath_file and not env.classpath_file.is_file():
                raise ValueError(f"{service.service_id} · {name}: falta el archivo de classpath.")
            for file in env.config_files:
                if not file.is_file():
                    raise ValueError(f"{service.service_id} · {name}: falta {file}")
    return catalog


def activate_project(directory: Path) -> Path:
    root = external_folder(directory)
    catalog = project_catalog(root)
    folders = [root / name for name in ("cases", "context", "indices", "knowledge")]
    if any(not item.resolve().is_relative_to(root) for item in [catalog, *folders]):
        raise ValueError("Las carpetas de trabajo deben estar dentro del proyecto.")
    project_services(catalog)
    for folder in folders:
        folder.mkdir(exist_ok=True)
    project_context = root / "context" / "project.md"
    if project_context.exists() and (not project_context.is_file() or not project_context.resolve().is_relative_to(root)):
        raise ValueError("El contexto debe ser un archivo del proyecto.")
    if not project_context.exists():
        with project_context.open("x", encoding="utf-8") as stream:
            stream.write("# Contexto del proyecto\n\nDescribe el alcance, las reglas y el vocabulario compartido.\n")
    os.environ["AS_IS_PROJECT_DIR"] = str(root)
    os.environ["CGR_WORK_ROOT"] = str(root / "indices")
    return root
