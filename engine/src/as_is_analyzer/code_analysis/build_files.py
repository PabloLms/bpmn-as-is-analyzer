from __future__ import annotations

import re
import tomllib
from pathlib import Path
from xml.etree import ElementTree as ET


def _name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element | None, name: str) -> str | None:
    if element is None:
        return None
    for child in element:
        if _name(child) == name and child.text:
            return child.text.strip()
    return None


def _maven_dependencies(path: Path) -> dict:
    root = ET.parse(path).getroot()
    properties_element = next((item for item in root if _name(item) == "properties"), None)
    properties = {
        _name(item): (item.text or "").strip()
        for item in (properties_element if properties_element is not None else [])
    }

    def resolve(value: str | None) -> str | None:
        if not value:
            return value
        match = re.fullmatch(r"\$\{([^}]+)\}", value)
        return properties.get(match.group(1), value) if match else value

    containers = []
    for child in root:
        if _name(child) == "dependencies":
            containers.append(("project", child))
        elif _name(child) == "dependencyManagement":
            managed = next((item for item in child if _name(item) == "dependencies"), None)
            if managed is not None:
                containers.append(("dependencyManagement", managed))

    dependencies = []
    for section, container in containers:
        for dependency in container:
            if _name(dependency) != "dependency":
                continue
            group_id = _child_text(dependency, "groupId")
            artifact_id = _child_text(dependency, "artifactId")
            if not group_id or not artifact_id:
                continue
            version = resolve(_child_text(dependency, "version"))
            dependencies.append({
                "group": resolve(group_id),
                "artifact": resolve(artifact_id),
                "version": version,
                "scope": _child_text(dependency, "scope") or "compile",
                "section": section,
                "source": path.as_posix(),
                "version_declared": version is not None,
            })
    parent = next((child for child in root if _name(child) == "parent"), None)
    return {
        "build_tool": "maven",
        "source": path.as_posix(),
        "parent": {
            "group": _child_text(parent, "groupId"),
            "artifact": _child_text(parent, "artifactId"),
            "version": _child_text(parent, "version"),
        },
        "dependencies": dependencies,
    }


GRADLE_DEPENDENCY = re.compile(
    r"\b(implementation|api|compileOnly|runtimeOnly|testImplementation|testRuntimeOnly|annotationProcessor|kapt|platform)\s*\(?\s*[\"']([^\"']+)[\"']",
    re.MULTILINE,
)
GRADLE_PLUGIN = re.compile(
    r"\bid\s*\(?\s*[\"']([^\"']+)[\"']\s*\)?\s+version\s+[\"']([^\"']+)[\"']"
)


def _gradle_dependencies(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    dependencies = []
    for match in GRADLE_DEPENDENCY.finditer(text):
        coordinates = match.group(2).split(":")
        if len(coordinates) < 2:
            continue
        dependencies.append({
            "group": coordinates[0],
            "artifact": coordinates[1],
            "version": coordinates[2] if len(coordinates) > 2 else None,
            "scope": match.group(1),
            "section": "dependencies",
            "source": path.as_posix(),
            "line": text.count("\n", 0, match.start()) + 1,
            "version_declared": len(coordinates) > 2,
        })
    plugins = [
        {"id": match.group(1), "version": match.group(2), "line": text.count("\n", 0, match.start()) + 1}
        for match in GRADLE_PLUGIN.finditer(text)
    ]
    return {"build_tool": "gradle", "source": path.as_posix(), "plugins": plugins, "dependencies": dependencies}


def analyze_build_files(target: Path) -> dict:
    root = target if target.is_dir() else target.parent
    build_files = []
    pom = root / "pom.xml"
    if pom.is_file():
        try:
            build_files.append(_maven_dependencies(pom))
        except ET.ParseError as exc:
            build_files.append({"build_tool": "maven", "source": pom.as_posix(), "error": str(exc), "dependencies": []})
    for filename in ("build.gradle", "build.gradle.kts"):
        gradle = root / filename
        if gradle.is_file():
            build_files.append(_gradle_dependencies(gradle))
    version_catalog = root / "gradle" / "libs.versions.toml"
    if version_catalog.is_file():
        with version_catalog.open("rb") as stream:
            catalog = tomllib.load(stream)
        build_files.append({
            "build_tool": "gradle-version-catalog",
            "source": version_catalog.as_posix(),
            "versions": catalog.get("versions", {}),
            "libraries": catalog.get("libraries", {}),
        })
    return {"build_files": build_files, "dependencies": [dep for item in build_files for dep in item.get("dependencies", [])]}