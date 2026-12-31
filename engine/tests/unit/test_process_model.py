import pytest
from pydantic import ValidationError

from as_is_analyzer.models.process import (
    Activity,
    Evidence,
    EvidenceStatus,
    Participant,
    ProcessModel,
    ReviewStatus,
)


def test_process_model_preserves_evidence_and_valid_references():
    model = ProcessModel(
        id="flow-1",
        name="Example flow",
        participants=[Participant(id="service-1", name="Service 1")],
        evidence=[Evidence(id="ev-1", status=EvidenceStatus.CODE_CONFIRMED, source="src/A.java")],
        activities=[
            Activity(
                id="activity-1",
                name="Submit request",
                participant_id="service-1",
                evidence_ids=["ev-1"],
                confidence=EvidenceStatus.CODE_CONFIRMED,
            )
        ],
    )

    assert model.activities[0].evidence_ids == ["ev-1"]
    assert model.status is ReviewStatus.DRAFT


def test_process_model_rejects_unknown_evidence_reference():
    with pytest.raises(ValidationError, match="missing evidence"):
        ProcessModel(
            id="flow-1",
            name="Example flow",
            activities=[Activity(id="activity-1", name="Unverified step", evidence_ids=["missing"])],
        )


def test_draft_model_cannot_generate_final_bpmn():
    model = ProcessModel(id="flow-1", name="Example flow")

    with pytest.raises(ValueError, match="explicitly approved"):
        model.require_approved()


def test_in_review_model_cannot_generate_final_bpmn():
    model = ProcessModel(id="flow-1", name="Example flow", status=ReviewStatus.IN_REVIEW)

    with pytest.raises(ValueError, match="explicitly approved"):
        model.require_approved()