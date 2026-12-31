"""Isolated CGR Javac provider. Only selected Java source bytes enter the workspace."""
from collections import OrderedDict
import hashlib
import json
from threading import Lock
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


# Cache only source positions, never source bytes. Keep entries private to the process.
_cache = OrderedDict()
_lock = Lock()


def _provider(root: Path):
    from codebase_rag.parsers.java_frontend.frontend import run_java_frontend

    result = run_java_frontend(root)
    print(json.dumps({
        "internal": [[*key, target.target_file, target.target_line, target.target_col]
                     for key, target in sorted(result.call_sites.items())],
        "external": sorted(result.external_sites),
    }))


def attribute(files: dict[str, bytes]) -> tuple[dict, set, str]:
    if not files:
        return {}, set(), "NO_SOURCES"
    if not shutil.which("javac") or not shutil.which("java"):
        return {}, set(), "JDK_UNAVAILABLE"
    project = Path(__file__).resolve().parents[4]
    relative = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    python = next((project / env / relative for env in (".venv-cgr", ".venv-cgr-linux")
                   if (project / env / relative).is_file()), None)
    if not python:
        return {}, set(), "CGR_UNAVAILABLE"
    digest = hashlib.sha256()
    for name, source in sorted(files.items()):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(source).digest())
    key = (python, shutil.which("javac"), shutil.which("java"), digest.digest())
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        with tempfile.TemporaryDirectory(prefix="java-facts-") as directory:
            root = Path(directory) / "sources"
            for name, data in files.items():
                if Path(name).is_absolute() or ".." in Path(name).parts or not name.endswith(".java"):
                    raise ValueError("Invalid source path")
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            env = {k: v for k, v in os.environ.items() if not k.startswith("CGR_")}
            env["CGR_HOME"] = str(Path(directory) / "cache")
            result = subprocess.run([str(python), "-I", str(Path(__file__).resolve()), str(root)],
                                    cwd=directory, env=env, capture_output=True, text=True,
                                    encoding="utf-8", timeout=120, check=True)
            facts = json.loads(result.stdout)
            calls = {tuple(row[:4]): tuple(row[4:]) for row in facts["internal"]}
            external = {tuple(row) for row in facts["external"]}
            if not calls and not external:
                return {}, set(), "NO_FACTS"
            with _lock:
                _cache[key] = calls, external, "AVAILABLE"
                if len(_cache) > 8:
                    _cache.popitem(last=False)
                return _cache[key]
    except subprocess.TimeoutExpired:
        return {}, set(), "TIMEOUT"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}, set(), "PROVIDER_FAILED"


if __name__ == "__main__":
    _provider(Path(sys.argv[1]))
