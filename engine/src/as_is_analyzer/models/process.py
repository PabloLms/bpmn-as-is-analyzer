from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EvidenceStatus(StrEnum):
    OBSERVED = "OBSERVED"
    CODE_CONFIRMED = "CODE_CONFIRMED"
    USER_CONFIRMED = "USER_CONFIRMED"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"


class ReviewStatus(StrEnum):
    DRAFT = "DRAFT"
    IN_REVIEW = "IN_REVIEW"
    APPROVED = "APPROVED"
    SUPERSEDED = "SUPERSEDED"


class Evidence(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    status: EvidenceStatus
    source: str
    locator: str | None = None
    excerpt: str | None = None
    observed_at: datetime | None = None


class ArtifactRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    name: str
    description: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class Activity(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    description: str | None = None
    participant_id: str | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: EvidenceStatus = EvidenceStatus.UNKNOWN


class Participant(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    kind: str = "service"
    lane: str | None = None


class ProcessModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    version: int = Field(default=1, ge=1)
    status: ReviewStatus = ReviewStatus.DRAFT
    description: str | None = None
    participants: list[Participant] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    approval: dict[str, Any] | None = None
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="before")
    @classmethod
    def reject_graph_payload(cls, value: Any) -> Any:
        if isinstance(value, dict) and (
            value.get("schema_version", 1) != 1
            or {"nodes", "sequence_flows", "message_flows"}.intersection(value)
        ):
            raise ValueError("Graph models require schema_version 2 and cannot use the v1 workflow")
        return value

    @model_validator(mode="after")
    def validate_references(self) -> ProcessModel:
        evidence_ids = {item.id for item in self.evidence}
        participant_ids = {item.id for item in self.participants}
        if len(evidence_ids) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique")
        if len(participant_ids) != len(self.participants):
            raise ValueError("Participant IDs must be unique")
        activity_ids = [item.id for item in self.activities]
        if len(set(activity_ids)) != len(activity_ids):
            raise ValueError("Activity IDs must be unique")
        for activity in self.activities:
            missing_evidence = set(activity.evidence_ids) - evidence_ids
            if missing_evidence:
                raise ValueError(
                    f"Activity {activity.id!r} references missing evidence: "
                    f"{', '.join(sorted(missing_evidence))}"
                )
            for artifact in activity.artifacts:
                missing_artifact_evidence = set(artifact.evidence_ids) - evidence_ids
                if missing_artifact_evidence:
                    raise ValueError(
                        f"Artifact {artifact.id!r} references missing evidence: "
                        f"{', '.join(sorted(missing_artifact_evidence))}"
                    )
            if activity.participant_id and activity.participant_id not in participant_ids:
                raise ValueError(
                    f"Activity {activity.id!r} references missing participant "
                    f"{activity.participant_id!r}"
                )
        return self

    def require_approved(self) -> None:
        if self.status is not ReviewStatus.APPROVED or not self.approval:
            raise ValueError("Only explicitly approved models can generate final BPMN")
        expected_hash = self.approval.get("content_sha256")
        if not expected_hash:
            raise ValueError("Approval must include a content hash")
        from as_is_analyzer.review.approval import _content_hash

        if expected_hash != _content_hash(self):
            raise ValueError("Approval is invalid because the model content has changed")
