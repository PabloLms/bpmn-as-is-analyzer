"""Open an external project without inspecting or changing Git state."""
import os
import shutil
import tempfile
from pathlib import Path

import yaml

from .locations import project_catalog
from .microservice_catalog import MicroserviceCatalog, load_catalog

CHECKOUT = Path(__file__).resolve().parents[3]
TEMPLATE = CHECKOUT / "config/microservices.example.yaml"
GITHUB_TEMPLATE = CHECKOUT / ".github"


def github_status(root: Path, source: Path = GITHUB_TEMPLATE) -> str:
    target = root / ".github"
    if not source.is_dir():
        raise ValueError("No se encuentra la carpeta .github del analizador.")
    if target.is_symlink():
        raise ValueError("La carpeta .github del proyecto no puede ser un enlace simbólico.")
    if not target.exists():
        return "missing"
    if not target.is_dir():
        raise ValueError("La ruta .github del proyecto no es una carpeta.")
    source_paths = {path.relative_to(source) for path in source.rglob("*")}
    target_paths = {path.relative_to(target) for path in target.rglob("*")}
    if source_paths != target_paths:
        return "different"
    for relative in source_paths:
        original, existing = source / relative, target / relative
        if original.is_symlink() or existing.is_symlink():
            if not (original.is_symlink() and existing.is_symlink() and os.readlink(original) == os.readlink(existing)):
                return "different"
        elif original.is_dir() and existing.is_dir():
            continue
        elif not (original.is_file() and existing.is_file() and original.read_bytes() == existing.read_bytes()):
            return "different"
    return "identical"


def install_github(root: Path, source: Path = GITHUB_TEMPLATE) -> None:
    target = root / ".github"
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ValueError("La ruta .github del proyecto debe ser una carpeta, no un enlace.")
    temporary = Path(tempfile.mkdtemp(prefix=".github-setup-", dir=root))
    staging = temporary / "new"
    backup = temporary / "previous"
    preserve_backup = False
    try:
        shutil.copytree(source, staging, symlinks=True)
        had_target = target.exists()
        if had_target:
            target.rename(backup)
        try:
            staging.rename(target)
        except Exception:
            if had_target:
                try:
                    backup.rename(target)
                except OSError as error:
                    preserve_backup = True
                    raise OSError(f"No se pudo restaurar .github; copia original conservada en {backup}.") from error
            raise
    finally:
        if not preserve_backup:
            shutil.rmtree(temporary)


def prepare_github(root: Path, choose, source: Path = GITHUB_TEMPLATE) -> bool:
    status = github_status(root, source)
    if status == "identical":
        return True
    if status == "missing":
        install_github(root, source)
        return True
    settings = root / "config" / "github.yml"
    if settings.is_symlink() or not settings.resolve().is_relative_to(root):
        raise ValueError("La configuración de .github debe estar dentro del proyecto.")
    data = yaml.safe_load(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    if data is None:
        data = {}
    if not isinstance(data, dict) or data.get("on_difference", "ask") not in ("ask", "replace", "keep"):
        raise ValueError("Configura on_difference como ask, replace o keep en config/github.yml.")
    decision = data.get("on_difference", "ask")
    remember = False
    if decision == "ask":
        result = choose()
        if result is None:
            return False
        decision, remember = result
        if decision not in {"replace", "keep"}:
            raise ValueError("Decisión de .github no válida.")
    if decision == "replace":
        install_github(root, source)
    if remember:
        data["on_difference"] = decision
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return True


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
