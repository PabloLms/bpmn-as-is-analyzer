from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from as_is_analyzer.models.process import ProcessModel, ReviewStatus
from as_is_analyzer.toon.codec import dump_process_model, load_process_model


def _history_key(entity_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", entity_id).strip("-.") or "unknown"


def _content_hash(model: ProcessModel) -> str:
    payload = model.model_dump(mode="json", exclude={"approval"})
    payload["status"] = ReviewStatus.APPROVED.value
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def review_hash(candidate: Path) -> str:
    digest = hashlib.sha256()
    for name in (candidate.name, "manifest.json", "context.md", "project-context.md", "review.md",
                 "graph-context.toon", "evidence.toon", "evidence.json", "correlation-report.json"):
        path = candidate.parent / name
        if path.is_file():
            with path.open("rb") as stream:
                digest.update(name.encode() + b"\0" + hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def check_submission(path: Path) -> None:
    record = path.with_name(path.name + ".review.sha256")
    if record.exists() and record.read_text(encoding="ascii") != review_hash(path):
        raise ValueError("Cambió el candidato, el informe o la evidencia. Revisa y envía un nuevo borrador.")


def submit_for_review(path: Path) -> ProcessModel:
    model = load_process_model(path)
    if model.status is not ReviewStatus.DRAFT:
        raise ValueError("Only DRAFT models can be submitted for review")
    model.status = ReviewStatus.IN_REVIEW
    model.updated_at = datetime.now(timezone.utc)
    path.write_text(dump_process_model(model, path), encoding="utf-8")
    path.with_name(path.name + ".review.sha256").write_text(review_hash(path), encoding="ascii")
    return model


def approve_model(path: Path, approver: str) -> ProcessModel:
    if not approver.strip():
        raise ValueError("An approver name is required")
    model = load_process_model(path)
    if model.status is not ReviewStatus.IN_REVIEW:
        raise ValueError("Only models explicitly placed IN_REVIEW can be approved")
    check_submission(path)
    model.status = ReviewStatus.APPROVED
    model.approval = {
        "approver": approver.strip(),
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "content_sha256": _content_hash(model),
    }
    path.write_text(dump_process_model(model, path), encoding="utf-8")
    return model


def verify_approval(model: ProcessModel) -> None:
    model.require_approved()
    if model.approval.get("content_sha256") != _content_hash(model):
        raise ValueError("Approval is invalid because the model content has changed")


def publish_approved_model(
    model: ProcessModel,
    knowledge_root: Path,
    flow_slug: str | None = None,
    model_format: str = "json",
) -> Path:
    verify_approval(model)
    slug = flow_slug or model.id.rsplit(":", 1)[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", slug.casefold()).strip("-")
    if not slug:
        raise ValueError("Flow slug must contain letters or numbers")
    if model_format not in {"json", "toon"}:
        raise ValueError("model_format must be 'json' or 'toon'")
    target = knowledge_root / "flows" / slug / f"approved-model.{model_format}"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        previous = load_process_model(target)
        if previous.id != model.id:
            raise ValueError(f"Flow slug {slug!r} already belongs to model {previous.id!r}")
        if previous.approval and previous.approval.get("content_sha256") == model.approval.get("content_sha256"):
            return target
        if model.version <= previous.version:
            raise ValueError("A changed approved model must increment its version")
        history_root = knowledge_root / "history" / _history_key(previous.id)
        history_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        (history_root / f"v{previous.version}-{stamp}.json").write_text(
            previous.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
    target.write_text(dump_process_model(model, target), encoding="utf-8")
    return target
