import shutil
from pathlib import Path

from as_is_analyzer.artifact_catalog.catalog import register_entity, register_relationship
from as_is_analyzer.context.resolver import build_context
from as_is_analyzer.discovery.registry import AnalyzerRegistry


def test_entity_registration_is_dynamic_and_alias_aware(tmp_path):
    first, created = register_entity(
        tmp_path / "knowledge", "Service", "Example Service", "Handles requests", ["example-api"], ["src/Main.java"]
    )
    second, created_again = register_entity(
        tmp_path / "knowledge", "Service", "example-api", evidence=["application.yml"]
    )

    assert created is True
    assert created_again is False
    assert second.id == first.id
    assert second.version == 2
    assert second.name == "Example Service"
    assert (tmp_path / "knowledge" / "history" / "service-example-service").exists()
    profile = tmp_path / "knowledge" / "services" / "example-service" / "profile.md"
    assert profile.exists()
    assert "ID estable" in profile.read_text(encoding="utf-8")
    assert "Descripción" in profile.read_text(encoding="utf-8")
    assert "Stable ID" not in profile.read_text(encoding="utf-8")


def test_custom_entity_type_creates_its_own_category(tmp_path):
    entity, created = register_entity(tmp_path / "knowledge", "New Capability", "Example")

    assert created is True
    assert (tmp_path / "knowledge" / "entities" / "new-capability" / "example" / "metadata.yaml").exists()


def test_service_template_renders_documentation_in_spanish(tmp_path):
    source = Path(__file__).parents[3] / "templates" / "knowledge" / "service" / "profile.md"
    target = tmp_path / "templates" / "knowledge" / "service" / "profile.md"
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)

    register_entity(tmp_path / "knowledge", "Service", "servicio-ejemplo", "Descripción de prueba")
    document = (tmp_path / "knowledge" / "services" / "servicio-ejemplo" / "profile.md").read_text(encoding="utf-8")

    assert "## Descripción" in document
    assert "## Evidencias" in document
    assert "Sin documentar." in document


def test_context_follows_explicit_relationships_only(tmp_path):
    knowledge = tmp_path / "knowledge"
    service, _ = register_entity(knowledge, "Service", "service-a", "A service", evidence=["src/A.java"])
    integration, _ = register_entity(knowledge, "Integration", "external-a", "An integration")
    unrelated, _ = register_entity(knowledge, "Service", "service-b", "Another service")
    register_relationship(knowledge, service.id, integration.id, "invokes", ["src/A.java"])

    context = build_context(knowledge, "service-a")

    assert set(context["entity_ids"]) == {service.id, integration.id}
    assert unrelated.id not in context["entity_ids"]
    assert context["consulted_documents"]


def test_analyzer_registry_keeps_planned_capabilities_unimplemented(tmp_path):
    catalog = tmp_path / "capabilities.yaml"
    catalog.write_text("analyzers:\n  java: PARTIAL\n  kafka: PLANNED\n", encoding="utf-8")
    registry = AnalyzerRegistry(catalog)
    registry.register("java", lambda target: {"target": target.name})

    assert registry.analyze(tmp_path, ["java"])["results"]["java"] == {"target": tmp_path.name}
    assert registry.capabilities["kafka"] == "PLANNED"