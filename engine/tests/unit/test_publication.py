"""Local Git objects only. Tests never use the workspace index or remote services."""
import subprocess
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[3]
audit = run_path(str(ROOT / "tools/review_release.py"))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (tmp_path / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    (tmp_path / "README.md").write_text("Public example.")
    manifest = tmp_path / audit["MANIFEST"]
    manifest.parent.mkdir()
    manifest.write_text(".gitignore\nREADME.md\n" + audit["MANIFEST"] + "\n")
    return tmp_path


def test_candidate_keeps_private_inputs_local(sample):
    for name in ("config/microservices.yml", "config/custom.yaml", "case-2/manifest.json",
                 "knowledge/flows/x/context.md", "examples/microservices/service/Module.java",
                 "experiments/service.log", "cases/x/report.md", "archive.zip", ".env.local",
                 "data/input/trace.har", "knowledge/index/test.sqlite", "analysis/copilot-input.json"):
        path = sample / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not a release file")
    allowed = audit["manifest"](sample)
    assert audit["candidate"](sample) == allowed
    assert not (sample / ".git").exists()
    assert not list(audit["inspect_candidate"](sample, allowed, allowed))
    (sample / "notes.md").write_text("new")
    assert list(audit["inspect_candidate"](sample, allowed, audit["candidate"](sample)))


@pytest.mark.parametrize("value", [
    b"gh" + b"p_" + b"a" * 28, b"password" + b"=test" + b"123456",
    b"example@" + b"mail.invalid", b"/home" + b"/someone/w", b"\x00bin",
    b"-----BEGIN " + b"PRIVATE KEY-----", b"10." + b"23.1.2",
])
def test_candidates_fail_without_printing_the_secret(value):
    result = list(audit["inspect"]("README.md", {"README.md"}, "100644", lambda: value))
    assert result and value not in str(result).encode()


def test_staged_and_historical_files_are_checked_despite_gitignore(sample):
    def local(*args):
        subprocess.run(["git", "-C", str(sample), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture", "-c", "commit.gpgsign=false", *args],
                       check=True, capture_output=True)
    local("init", "-q")
    local("add", ".")
    allowed = audit["manifest"](sample)
    check = audit["git_snapshot"]
    assert not list(check(sample, allowed))
    hidden = sample / ".env"
    hidden.write_text("local-only")
    local("add", "-f", ".env")
    assert any("índice" in e for e in check(sample, allowed))
    local("commit", "-qm", "fixture")
    local("rm", "--cached", ".env")
    local("commit", "-qm", "omit")
    errors = list(check(sample, allowed))
    assert any("historia" in e for e in errors)
    assert all("local-only" not in e for e in errors)
    assert hidden.read_text() == "local-only"


def test_candidate_blocks_link_binary_and_traversal(sample):
    for mode in ("120000", "160000"):
        assert list(audit["inspect"]("README.md", {"README.md"}, mode, lambda: pytest.fail("read denied")))
    with (sample / audit["MANIFEST"]).open("a") as stream:
        stream.write("../forbidden\n")
    with pytest.raises(ValueError):
        audit["manifest"](sample)


def test_reject_linked_manifest(sample):
    path = sample / audit["MANIFEST"]
    original = path.rename(sample / "original")
    path.symlink_to(original)
    with pytest.raises(ValueError):
        audit["manifest"](sample)
