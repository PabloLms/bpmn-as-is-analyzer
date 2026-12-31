"""External review records for v2. Never publish or rewrite the candidate."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from as_is_analyzer.models.process_v2 import ProcessModelV2, Text
from as_is_analyzer.toon.codec import parse_model_payload

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: Text
    version: int
    model_sha256: Digest
    context_sha256: Digest
    evidence_sha256: Digest
    template_version: Text
    template_sha256: Digest


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["IN_REVIEW"]
    submitted_at: AwareDatetime
    snapshot: Snapshot


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["APPROVED"]
    approver: Text
    approved_at: AwareDatetime
    review_sha256: Digest
    accepted_partial: bool = False


class Approval(Decision):
    decision_sha256: Digest


def _decision_hash(decision: Decision) -> str:
    data = decision.model_dump(mode="json", exclude={"decision_sha256"})
    if not data.get("accepted_partial"):
        data.pop("accepted_partial", None)
    return _digest(json.dumps(data, sort_keys=True).encode())


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(model: Path, context: Path, evidence: Path, template_dir: Path) -> Snapshot:
    if not context or not evidence:
        raise ValueError("v2 review requires --context and --evidence")
    raw = model.read_bytes()
    graph = ProcessModelV2.model_validate(parse_model_payload(raw.decode("utf-8"), model.suffix))
    if graph.id.startswith("case7_") or model.name == "candidate.toon" and model.parent.name == "modeling":
        from .agent_case import verify_inputs
        verify_inputs(model, context, evidence)
    for path in (context, evidence):
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or empty review input: {path}")
    if len({p.resolve() for p in (model, context, evidence)}) != 3:
        raise ValueError("Model, context and evidence must be separate files")
    files = {p.relative_to(template_dir).as_posix(): _file_hash(p)
             for p in template_dir.rglob("*") if p.is_file()}
    required = {"template-version.yaml", "layout-standard.yaml", "element-mapping.yaml",
                "naming-conventions.yaml", "collaboration-base.bpmn"}
    if not required.issubset(files):
        raise ValueError("Incomplete Camunda template")
    try:
        meta = yaml.safe_load((template_dir / "template-version.yaml").read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError("Invalid template metadata") from exc
    if not isinstance(meta, dict) or not meta.get("version"):
        raise ValueError("Missing template version")
    return Snapshot(model_id=graph.id, version=graph.version, model_sha256=_digest(raw),
                    context_sha256=_file_hash(context), evidence_sha256=_file_hash(evidence),
                    template_version=str(meta["version"]),
                    template_sha256=_digest(json.dumps(files, sort_keys=True).encode()))


def record_paths(model: Path) -> tuple[Path, Path]:
    return tuple(model.with_name(model.name + suffix) for suffix in (".review.json", ".approval.json"))


def _create(path: Path, record: BaseModel) -> None:
    with path.open("x", encoding="utf-8") as stream:
        stream.write(record.model_dump_json(indent=2) + "\n")


def submit_v2(model: Path, context: Path, evidence: Path, template_dir: Path) -> Review:
    review_path, approval_path = record_paths(model)
    if approval_path.exists():
        raise ValueError("An approval already exists for this candidate")
    snapshot = _snapshot(model, context, evidence, template_dir)
    review = Review(status="IN_REVIEW", submitted_at=datetime.now(timezone.utc), snapshot=snapshot)
    _create(review_path, review)
    return review


def check_review(model: Path, context: Path, evidence: Path, template_dir: Path) -> tuple[Review, str]:
    review_path, _ = record_paths(model)
    if not review_path.is_file():
        raise ValueError("Submit the v2 candidate for review first")
    raw = review_path.read_bytes()
    review = Review.model_validate_json(raw)
    if review.snapshot != _snapshot(model, context, evidence, template_dir):
        raise ValueError("Review invalidated: model, context, evidence or template changed")
    return review, _digest(raw)


def approve_v2(model: Path, context: Path, evidence: Path, template_dir: Path,
               approver: str, *, review_digest: str | None = None,
               accept_partial: bool = False) -> Approval:
    review, digest = check_review(model, context, evidence, template_dir)
    partial = False
    if review.snapshot.model_id.startswith("case7_"):
        if not review_digest or review_digest != digest:
            raise ValueError("Explicit reviewed digest required")
        partial = ProcessModelV2.model_validate(parse_model_payload(model.read_text(encoding="utf-8"), model.suffix)).coverage == "PARTIAL"
        if partial and not accept_partial:
            raise ValueError("Explicit acceptance of partial coverage required")
    decision = Decision(status="APPROVED", approver=approver, approved_at=datetime.now(timezone.utc),
                        review_sha256=digest, accepted_partial=partial)
    approval = Approval(**decision.model_dump(), decision_sha256=_decision_hash(decision))
    if approval.approved_at < review.submitted_at:
        raise ValueError("Approval predates review")
    _create(record_paths(model)[1], approval)
    return approval


def verify_v2(model: Path, context: Path, evidence: Path, template_dir: Path) -> Approval:
    review, digest = check_review(model, context, evidence, template_dir)
    approval_path = record_paths(model)[1]
    if not approval_path.is_file():
        raise ValueError("Missing external approval")
    approval = Approval.model_validate_json(approval_path.read_bytes())
    if review.snapshot.model_id.startswith("case7_"):
        graph = ProcessModelV2.model_validate(parse_model_payload(model.read_text(encoding="utf-8"), model.suffix))
        if (graph.coverage == "PARTIAL") != approval.accepted_partial:
            raise ValueError("Coverage differs from human decision")
    if approval.decision_sha256 != _decision_hash(approval):
        raise ValueError("Approval metadata changed")
    if approval.review_sha256 != digest or approval.approved_at < review.submitted_at:
        raise ValueError("Approval does not match the review")
    return approval
