import json
import shutil
from pathlib import Path

import pytest

from as_is_analyzer.cli import build_parser, run
from as_is_analyzer.models.process_v2 import ProcessModelV2
from as_is_analyzer.review.approval_v2 import approve_v2, record_paths, submit_v2, verify_v2
from as_is_analyzer.toon.codec import dump_process_model


@pytest.fixture
def bundle(tmp_path):
    root = Path(__file__).resolve().parents[3]
    candidate = tmp_path / "candidate.json"
    shutil.copy(root / "examples/process-v2.json", candidate)
    context = tmp_path / "context.md"
    context.write_text("Caso sintético", encoding="utf-8")
    evidence = tmp_path / "evidence.json"
    evidence.write_text('{"E1":"demo"}', encoding="utf-8")
    template = shutil.copytree(root / "templates/camunda7", tmp_path / "template")
    return candidate, context, evidence, template


@pytest.mark.parametrize("suffix", [".json", ".toon"])
def test_review_cli(bundle, suffix, monkeypatch, capsys):
    candidate, context, evidence, template = bundle
    monkeypatch.chdir(candidate.parent)
    graph = ProcessModelV2.model_validate_json(candidate.read_bytes())
    path = candidate.with_suffix(suffix)
    path.write_text(dump_process_model(graph, path), encoding="utf-8")
    before = path.read_bytes()

    def cli(command, *extra):
        args = [command, "--model", str(path), "--context", str(context),
                "--evidence", str(evidence), "--template-dir", str(template), *extra]
        assert run(build_parser().parse_args(args)) == 0

    cli("submit-model")
    cli("validate-model")
    assert "IN_REVIEW" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Missing external approval"):
        cli("validate-model", "--require-approved")
    cli("approve-model", "--approver", "Reviewer")
    cli("validate-model", "--require-approved")
    output = capsys.readouterr().out
    assert "APPROVED" in output and "PARTIAL" in output
    assert path.read_bytes() == before
    assert not Path("knowledge").exists()


@pytest.mark.parametrize("index", range(5))
def test_invalidation(bundle, index):
    submit_v2(*bundle)
    approve_v2(*bundle, "Reviewer")
    assert verify_v2(*bundle).approver == "Reviewer"
    path = [*bundle[:3], bundle[3] / "layout-standard.yaml", record_paths(bundle[0])[0]][index]
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="invalidated|does not match"):
        verify_v2(*bundle)


def test_no_bypass_or_overwrite(bundle):
    with pytest.raises(ValueError, match="Submit"):
        approve_v2(*bundle, "Reviewer")
    submit_v2(*bundle)
    with pytest.raises(FileExistsError):
        submit_v2(*bundle)
    with pytest.raises(ValueError):
        approve_v2(*bundle, "  ")
    bundle[1].write_text("Changed")
    with pytest.raises(ValueError, match="invalidated"):
        approve_v2(*bundle, "Reviewer")


def test_approval_requires_metadata(bundle):
    submit_v2(*bundle)
    approve_v2(*bundle, "Reviewer")
    with pytest.raises(FileExistsError):
        approve_v2(*bundle, "Other")
    path = record_paths(bundle[0])[1]
    data = json.loads(path.read_bytes())
    del data["approver"]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="approver"):
        verify_v2(*bundle)


def test_detect_edited_approver(bundle):
    submit_v2(*bundle)
    approve_v2(*bundle, "Reviewer")
    path = record_paths(bundle[0])[1]
    path.write_text(path.read_text().replace("Reviewer", "Someone else"))
    with pytest.raises(ValueError, match="metadata changed"):
        verify_v2(*bundle)
