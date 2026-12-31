from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


RUNNER_ROOT = Path(__file__).resolve().parents[3] / "java" / "sootup-runner"


def _java_environment() -> tuple[str, str, dict[str, str]]:
    environment = os.environ.copy()
    java_home = environment.get("JAVA_HOME")
    if java_home:
        java_bin = Path(java_home) / "bin"
        environment["PATH"] = f"{java_bin}{os.pathsep}{environment.get('PATH', '')}"
    java = shutil.which("java", path=environment.get("PATH"))
    maven = shutil.which("mvn", path=environment.get("PATH"))
    if not java:
        raise RuntimeError("SootUp requires Java; set JAVA_HOME or add java to PATH")
    if not maven:
        raise RuntimeError("SootUp helper requires Maven; add mvn to PATH")
    return java, maven, environment


def analyze_bytecode(
    bytecode_roots: list[Path],
    classpath_entries: list[Path],
    entry_class: str,
    entry_method: str,
    work_dir: Path,
    timeout_seconds: int = 180,
) -> dict:
    """Build only the analyzer helper, then run SootUp against configured existing bytecode."""
    if not entry_class.strip() or not entry_method.strip():
        raise ValueError("entry_class and entry_method are required")
    work_dir = work_dir.expanduser().resolve()
    available = [path.expanduser().resolve() for path in [*bytecode_roots, *classpath_entries] if path.exists()]
    if not available:
        raise ValueError("No configured bytecode or dependency classpath entries exist")
    java, maven, environment = _java_environment()
    work_dir.mkdir(parents=True, exist_ok=True)
    classpath_file = work_dir / "sootup-classpath.txt"
    pom = RUNNER_ROOT / "pom.xml"
    build = [
        maven, "-q", "-f", str(pom), "-DskipTests", "compile", "dependency:build-classpath",
        f"-Dmdep.outputFile={classpath_file}",
    ]
    subprocess.run(build, cwd=RUNNER_ROOT, env=environment, check=True, capture_output=True, text=True, timeout=timeout_seconds)
    dependencies = classpath_file.read_text(encoding="utf-8").strip()
    helper_classes = RUNNER_ROOT / "target" / "classes"
    runner_classpath = os.pathsep.join([str(helper_classes), dependencies])
    command = [
        java, "-cp", runner_classpath, "local.asis.SootUpRunner",
        "--entry-class", entry_class,
        "--entry-method", entry_method,
    ]
    for entry in available:
        command.extend(["--classpath", str(entry)])
    completed = subprocess.run(
        command, cwd=RUNNER_ROOT, env=environment, check=True, capture_output=True, text=True, timeout=timeout_seconds
    )
    result = json.loads(completed.stdout)
    result["configured_bytecode_entries"] = [path.as_posix() for path in available]
    return result