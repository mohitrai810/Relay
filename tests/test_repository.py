import os
import hashlib
import subprocess

import pytest

from relay.repository import (
    RepositoryInspectionError,
    inspect_repository,
    inspect_repository_file,
)
from relay.cli.main import app
from relay.database import Base
from relay.models import Project, RepositoryFileEvidence, RepositorySnapshot
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner


def _git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        timeout=10,
        env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    )


def test_inspection_records_head_changed_and_non_ignored_paths(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "relay-test@example.invalid")
    _git(root, "config", "user.name", "Relay Test")
    (root / "tracked.txt").write_text("before", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "--quiet", "-m", "initial")
    (root / "tracked.txt").write_text("after", encoding="utf-8")
    (root / "new.txt").write_text("untracked", encoding="utf-8")
    (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (root / "ignored.txt").write_text("ignored", encoding="utf-8")

    snapshot = inspect_repository(root)

    assert snapshot.head_commit
    assert snapshot.branch in {"master", "main"}
    assert set(snapshot.changed_files) == {"tracked.txt", "new.txt", ".gitignore"}
    assert set(snapshot.files) == {"tracked.txt", "new.txt", ".gitignore"}
    assert "ignored.txt" not in snapshot.files
    assert (root / "tracked.txt").read_text(encoding="utf-8") == "after"


def test_inspection_requires_repository_root(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    subdirectory = root / "subdirectory"
    subdirectory.mkdir()

    with pytest.raises(RepositoryInspectionError, match="Select the repository root"):
        inspect_repository(subdirectory)


def test_inspection_rejects_non_repository(tmp_path):
    with pytest.raises(RepositoryInspectionError):
        inspect_repository(tmp_path)


def test_file_evidence_hashes_selected_utf8_file_without_returning_contents(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    selected = root / "README.md"
    body = "Rollback checklist\nKeep the prior release.\n"
    selected.write_text(body, encoding="utf-8")
    stored_bytes = selected.read_bytes()

    evidence = inspect_repository_file(root, "README.md", ["README.md"])

    assert evidence.file_path == "README.md"
    assert evidence.content_hash == hashlib.sha256(stored_bytes).hexdigest()
    assert evidence.size_bytes == len(stored_bytes)
    assert evidence.line_count == 2
    assert not hasattr(evidence, "content")


def test_file_evidence_validates_selected_line_range_without_reading_it_back(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "notes.txt").write_text("first\nsecond\nthird\n", encoding="utf-8")

    evidence = inspect_repository_file(
        root, "notes.txt", ["notes.txt"], start_line=2, end_line=3
    )

    assert (evidence.start_line, evidence.end_line) == (2, 3)
    assert not hasattr(evidence, "content")
    with pytest.raises(RepositoryInspectionError, match="within 1..3"):
        inspect_repository_file(root, "notes.txt", ["notes.txt"], start_line=2, end_line=4)
    with pytest.raises(RepositoryInspectionError, match="both start and end"):
        inspect_repository_file(root, "notes.txt", ["notes.txt"], start_line=2)


@pytest.mark.parametrize("relative_path", ["../outside.txt", ".env", ".env.production", "id_rsa"])
def test_file_evidence_rejects_traversal_and_credential_files(tmp_path, relative_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".env").write_text("secret", encoding="utf-8")
    (root / "id_rsa").write_text("private key", encoding="utf-8")

    with pytest.raises(RepositoryInspectionError):
        inspect_repository_file(root, relative_path, [relative_path])


def test_repo_inspect_command_persists_local_evidence(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "relay-test@example.invalid")
    _git(root, "config", "user.name", "Relay Test")
    (root / "README.md").write_text("sample", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "--quiet", "-m", "initial")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as setup:
        setup.add(Project(name="Repo CLI test"))
        setup.commit()
    monkeypatch.setattr("relay.cli.main.initialize_database", lambda: None)
    monkeypatch.setattr("relay.cli.main.get_session_factory", lambda: lambda: Session(engine))

    result = CliRunner().invoke(app, ["repo", "inspect", str(root), "--project", "Repo CLI test"])

    assert result.exit_code == 0, result.output
    assert "No files were read or changed" in result.output
    with Session(engine) as session:
        evidence = session.scalar(select(RepositorySnapshot))
        assert evidence is not None
        assert evidence.head_commit
        assert evidence.files == ["README.md"]
    engine.dispose()


def test_repo_evidence_command_stores_hash_not_file_text(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "relay-test@example.invalid")
    _git(root, "config", "user.name", "Relay Test")
    secret_sentinel = "PRIVATE-CONTENT-MUST-NOT-LEAK"
    (root / "rollback.py").write_text(f"# {secret_sentinel}\npass\n", encoding="utf-8")
    _git(root, "add", "rollback.py")
    _git(root, "commit", "--quiet", "-m", "initial")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as setup:
        setup.add(Project(name="Repo file evidence CLI"))
        setup.commit()
    monkeypatch.setattr("relay.cli.main.initialize_database", lambda: None)
    monkeypatch.setattr("relay.cli.main.get_session_factory", lambda: lambda: Session(engine))

    runner = CliRunner()
    inspected = runner.invoke(
        app, ["repo", "inspect", str(root), "--project", "Repo file evidence CLI"]
    )
    assert inspected.exit_code == 0, inspected.output
    result = runner.invoke(
        app, ["repo", "evidence", "rollback.py", "--project", "Repo file evidence CLI", "--lines", "1:2"]
    )

    assert result.exit_code == 0, result.output
    assert secret_sentinel not in result.output
    assert "File content was not stored or printed." in result.output
    with Session(engine) as session:
        evidence = session.scalar(select(RepositoryFileEvidence))
        assert evidence is not None
        assert evidence.file_path == "rollback.py"
        assert evidence.content_hash
        assert evidence.size_bytes > 0
        assert (evidence.start_line, evidence.end_line) == (1, 2)
    engine.dispose()
