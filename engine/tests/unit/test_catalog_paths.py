import os
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from as_is_analyzer.microservice_catalog import (
    ConfigurationRepository,
    EnvironmentConfig,
    MicroserviceCatalog,
    MicroserviceConfig,
    load_catalog,
    save_catalog,
)


@pytest.mark.parametrize("field", ["service_id", "display_name", "repository_path"])
@pytest.mark.parametrize("value", ["", "  ", None])
def test_required_service_fields_cannot_be_blank(field, value):
    data = {"service_id": "example", "display_name": "Example", "repository_path": ".", field: value}
    with pytest.raises(ValidationError):
        MicroserviceConfig.model_validate(data)


@pytest.mark.parametrize("field", ["repository_id", "environment", "repository_path"])
@pytest.mark.parametrize("value", ["", "  ", None])
def test_required_configuration_repository_fields_cannot_be_blank(field, value):
    data = {"repository_id": "config-dev", "environment": "dev", "repository_path": ".", field: value}
    with pytest.raises(ValidationError):
        ConfigurationRepository.model_validate(data)


@pytest.mark.parametrize("field", ["source_roots", "bytecode_roots"])
@pytest.mark.parametrize("value", [None, "src/main/java", [""], ["  "], [None]])
def test_root_arrays_reject_invalid_values(field, value):
    data = {"service_id": "example", "display_name": "Example", "repository_path": ".", field: value}
    with pytest.raises(ValidationError):
        MicroserviceConfig.model_validate(data)


def test_relative_and_absolute_roots_round_trip(tmp_path):
    repository = tmp_path / "service with spaces"
    external = tmp_path / "external" / "classes"
    path = tmp_path / "catalog.yaml"
    document = {"services": [{
        "service_id": "example",
        "display_name": "Example",
        "repository_path": str(repository),
        "source_roots": [str(Path("module-a/src/main/java")), str(Path("module-b/src/main/java"))],
        "bytecode_roots": [str(Path("module-a/target/classes")), str(external)],
        "environments": {"local": {}},
    }]}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    catalog = load_catalog(path)
    service = catalog.services[0]
    assert service.source_roots == [repository / "module-a/src/main/java", repository / "module-b/src/main/java"]
    assert service.bytecode_roots == [repository / "module-a/target/classes", external]

    save_catalog(catalog, path)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))["services"][0]
    assert saved["source_roots"] == [str(Path("module-a/src/main/java")), str(Path("module-b/src/main/java"))]
    assert saved["bytecode_roots"] == [str(Path("module-a/target/classes")), str(external)]
    assert "aliases" not in saved
    assert "java_version" not in saved
    assert load_catalog(path) == catalog


def test_empty_roots_survive_saving_without_enabling_discovery(tmp_path):
    source = tmp_path / "module/src/main/java"
    source.mkdir(parents=True)
    (source / "Example.java").write_text("class Example {}", encoding="utf-8")
    catalog = MicroserviceCatalog(services=[MicroserviceConfig(
        service_id="example",
        display_name="Example",
        repository_path=tmp_path,
        source_roots=[],
        bytecode_roots=[],
        environments={"local": EnvironmentConfig()},
    )])
    path = tmp_path / "catalog.yaml"

    save_catalog(catalog, path)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))["services"][0]
    assert saved["source_roots"] == []
    assert saved["bytecode_roots"] == []
    assert saved["environments"]["local"] == {}
    assert load_catalog(path) == catalog


@pytest.mark.skipif(os.name != "nt", reason="Windows native paths require Windows")
def test_windows_native_paths(tmp_path):
    repository = tmp_path / "service with spaces"
    path = tmp_path / "catalog.yaml"
    document = {"services": [{
        "service_id": "example",
        "display_name": "Example",
        "repository_path": str(repository),
        "source_roots": [str(Path("module/src/main/java"))],
        "bytecode_roots": [str(Path("module/target/classes"))],
    }]}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    service = load_catalog(path).services[0]
    assert service.source_roots == [repository / "module/src/main/java"]
    assert service.bytecode_roots == [repository / "module/target/classes"]