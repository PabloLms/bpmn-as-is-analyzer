from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from filelock import FileLock


EXCLUDED_NAMES = {".git", ".idea", ".gradle", ".venv", ".cgr", "target", "build", "out", "node_modules"}
EXCLUDED_PATTERNS = (
    ".env", ".env.*", "*.env", "*.yml", "*.yaml", "*.properties", "*.json", "*.jsonl",
    "*.csv", "*.xml", "*.log", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.jar",
    "*.war", "*.ear", "*.zip", "*.xlsx",
)


@dataclass(frozen=True)
class CachedIndex:
    directory: Path
    mirror: Path
    project_name: str
    fingerprint: str
    cache_key: str
    status: str


class SourceChangedError(ValueError):
    pass


class CacheValidationError(ValueError):
    pass


def _is_link_or_reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def ignored_replica_names(directory: str, names: list[str]) -> set[str]:
    ignored = {name for name in names if name.casefold() in EXCLUDED_NAMES}
    ignored.update(
        name for name in names
        if _is_link_or_reparse(Path(directory) / name)
    )
    ignored.update(
        name for name in names
        if name.casefold() != "pom.xml"
        and any(Path(name.casefold()).match(pattern) for pattern in EXCLUDED_PATTERNS)
    )
    return ignored


def source_fingerprint(repository: Path) -> str:
    root = repository.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Repository must be a directory")
    digest = hashlib.sha256()

    def add(value: bytes) -> None:
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)

    def raise_walk_error(error: OSError) -> None:
        raise error

    for current, directories, filenames in os.walk(root, followlinks=False, onerror=raise_walk_error):
        ignored = ignored_replica_names(current, directories + filenames)
        directories[:] = sorted(name for name in directories if name not in ignored)
        for name in directories:
            add(b"directory")
            add((Path(current) / name).relative_to(root).as_posix().encode("utf-8"))
        for name in sorted(name for name in filenames if name not in ignored):
            path = Path(current) / name
            if not path.resolve(strict=True).is_relative_to(root):
                raise ValueError("Source file resolves outside repository")
            file_digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    file_digest.update(block)
            add(b"file")
            add(path.relative_to(root).as_posix().encode("utf-8"))
            add(file_digest.digest())
    return digest.hexdigest()


def _valid_database(path: Path, project_name: str) -> bool:
    if not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
            check = connection.execute("PRAGMA quick_check(1)").fetchone()
            project = connection.execute(
                "SELECT 1 FROM cgr_nodes WHERE label = ? AND key = ? LIMIT 1", ("Project", project_name)
            ).fetchone()
            return bool(check and check[0] == "ok" and project)
    except sqlite3.Error:
        return False


def index_lock(root: Path, cache_key: str) -> FileLock:
    return FileLock(str(root / "i" / f"{cache_key[:8]}.lock"), timeout=1500)


def list_registered_indices(root: Path) -> list[dict]:
    cache_root = root / "i"
    if not cache_root.is_dir():
        return []
    results = []
    for metadata_path in sorted(cache_root.glob("*/metadata.json")):
        directory = metadata_path.parent
        try:
            if directory.is_symlink() or metadata_path.is_symlink() or not directory.resolve().is_relative_to(cache_root.resolve()):
                continue
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            identity = metadata["identity"]
            if not isinstance(identity, dict) or identity.get("format_version") != 1:
                continue
            service_id = identity["service_id"]
            fingerprint = identity["source_fingerprint"]
            if not isinstance(service_id, str) or not isinstance(fingerprint, str) or len(fingerprint) != 64:
                continue
            encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
            cache_key = hashlib.sha256(encoded).hexdigest()
            project_name = f"cgr_{cache_key[:24]}"
            mirror_name = hashlib.sha256(service_id.encode("utf-8")).hexdigest()[:12]
            if not directory.name.startswith(f"{cache_key[:8]}-") or metadata.get("project_name") != project_name or metadata.get("mirror_name") != mirror_name:
                continue
            mirror = directory / "r" / mirror_name
            if not mirror.is_dir() or not mirror.resolve().is_relative_to(directory.resolve()):
                continue
            results.append({
                "service_id": service_id,
                "source_fingerprint": fingerprint,
                "cache_key": cache_key,
                "project_name": project_name,
                "directory": directory,
                "status": "REGISTERED" if (directory / "graph.sqlite").is_file() else "MISSING_DATABASE",
            })
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return results


def obtain_index(
    root: Path,
    service_id: str,
    repository: Path,
    tool_signature: str,
    build: Callable[[Path, str, str], Path],
) -> CachedIndex:
    repository = repository.expanduser().resolve(strict=True)
    fingerprint = source_fingerprint(repository)
    identity = {
        "format_version": 1,
        "service_id": service_id,
        "repository_key": hashlib.sha256(os.path.normcase(str(repository)).encode("utf-8")).hexdigest(),
        "source_fingerprint": fingerprint,
        "tool_signature": tool_signature,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cache_key = hashlib.sha256(encoded).hexdigest()
    cache_root = root / "i"
    cache_root.mkdir(parents=True, exist_ok=True)
    project_name = f"cgr_{cache_key[:24]}"
    mirror_name = hashlib.sha256(service_id.encode("utf-8")).hexdigest()[:12]
    with index_lock(root, cache_key):
        if source_fingerprint(repository) != fingerprint:
            raise SourceChangedError("Source changed while waiting for the index")
        for directory in sorted(cache_root.glob(f"{cache_key[:8]}-*")):
            metadata_path = directory / "metadata.json"
            try:
                if directory.is_symlink() or metadata_path.is_symlink() or (directory / "graph.sqlite").is_symlink():
                    continue
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                if not isinstance(metadata, dict):
                    continue
                mirror = directory / "r" / mirror_name
                valid = (
                    metadata.get("identity") == identity
                    and metadata.get("project_name") == project_name
                    and metadata.get("mirror_name") == mirror_name
                    and not mirror.is_symlink()
                    and mirror.is_dir()
                    and mirror.resolve().is_relative_to(directory.resolve())
                    and source_fingerprint(mirror) == fingerprint
                    and _valid_database(directory / "graph.sqlite", project_name)
                )
            except (OSError, KeyError, TypeError, ValueError):
                continue
            if valid:
                if source_fingerprint(repository) != fingerprint:
                    raise SourceChangedError("Source changed while validating the index")
                return CachedIndex(directory, mirror, project_name, fingerprint, cache_key, "REUSED")
        directory = cache_root / f"{cache_key[:8]}-{uuid.uuid4().hex[:8]}"
        directory.mkdir(exist_ok=False)
        mirror = build(directory, project_name, fingerprint)
        expected_parent = directory / "r"
        if mirror.parent != expected_parent or mirror.name != mirror_name or not mirror.is_dir():
            raise CacheValidationError("Index builder returned an invalid replica")
        if source_fingerprint(mirror) != fingerprint or source_fingerprint(repository) != fingerprint:
            raise SourceChangedError("Source changed while the index was being built")
        if not _valid_database(directory / "graph.sqlite", project_name):
            raise CacheValidationError("Index database is incomplete or invalid")
        metadata = {"identity": identity, "project_name": project_name, "mirror_name": mirror.name}
        temporary = directory / "metadata.tmp"
        temporary.write_text(json.dumps(metadata, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, directory / "metadata.json")
        return CachedIndex(directory, mirror, project_name, fingerprint, cache_key, "BUILT")