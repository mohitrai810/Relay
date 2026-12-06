import os
import subprocess

import pytest

from relay.repository import RepositoryInspectionError, inspect_repository
from relay.cli.main import app
from relay.database import Base
from relay.models import Project, RepositorySnapshot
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
