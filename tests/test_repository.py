import os
import hashlib
import subprocess
from pathlib import Path

import pytest

from relay.repository import (
    RepositoryInspectionError,
    inspect_repository,
    inspect_repository_file,
    read_repository_excerpt,
    search_repository_files,
)
from relay.cli.main import app
from relay.database import Base
from relay.models import (
    Project,
    RepositoryExcerpt,
    RepositoryFileEvidence,
    RepositorySnapshot,
    RepositoryTestResult,
)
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


def test_repository_search_ranks_path_and_content_matches_without_returning_text(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "rollback.py").write_text(
        "def rollback_release(backup):\n    restore(backup)\n", encoding="utf-8"
    )
    (root / "storage.py").write_text("def restore_backup(path):\n    pass\n", encoding="utf-8")
    (root / "unrelated.py").write_text("def render_dashboard():\n    pass\n", encoding="utf-8")

    candidates = search_repository_files(
        root, "Implement rollback backup safety", ["rollback.py", "storage.py", "unrelated.py"]
    )

    assert [candidate.file_path for candidate in candidates] == ["rollback.py", "storage.py"]
    assert candidates[0].path_matches == ("rollback",)
    assert "rollback" in candidates[0].content_matches
    assert candidates[1].content_matches == ("backup",)
    assert not hasattr(candidates[0], "content")


def test_repository_search_refuses_empty_queries_and_caps_inventory(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    with pytest.raises(RepositoryInspectionError, match="searchable word"):
        search_repository_files(root, "it and", [])
    with pytest.raises(RepositoryInspectionError, match="inventory exceeds"):
        search_repository_files(root, "rollback", ["x"] * 20_001)


def test_repository_excerpt_returns_only_selected_bounded_lines(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    body = "before\nkeep this\nrestore safely\nafter\n"
    (root / "rollback.py").write_text(body, encoding="utf-8")

    excerpt = read_repository_excerpt(
        root, "rollback.py", ["rollback.py"], start_line=2, end_line=3
    )

    assert excerpt.content == "keep this\nrestore safely"
    assert (excerpt.start_line, excerpt.end_line) == (2, 3)
    assert excerpt.file_hash == hashlib.sha256((root / "rollback.py").read_bytes()).hexdigest()
    assert excerpt.excerpt_hash == hashlib.sha256(excerpt.content.encode()).hexdigest()


@pytest.mark.parametrize("relative_path", ["../outside.txt", ".env", "id_rsa", "not-indexed.py"])
def test_repository_excerpt_refuses_unsafe_or_unselected_paths(tmp_path, relative_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".env").write_text("TOP_SECRET_TOKEN=abcdef", encoding="utf-8")
    (root / "id_rsa").write_text("private", encoding="utf-8")
    with pytest.raises(RepositoryInspectionError):
        read_repository_excerpt(root, relative_path, [".env", "id_rsa"], start_line=1, end_line=1)


def test_repository_excerpt_refuses_secret_values_and_excessive_ranges(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "settings.py").write_text(
        'TOKEN = "sk-1234567890123456789012345678"\n' + ("safe\n" * 61),
        encoding="utf-8",
    )
    with pytest.raises(RepositoryInspectionError, match="credential"):
        read_repository_excerpt(root, "settings.py", ["settings.py"], start_line=1, end_line=1)
    with pytest.raises(RepositoryInspectionError, match="cannot exceed 60 lines"):
        read_repository_excerpt(root, "settings.py", ["settings.py"], start_line=1, end_line=61)


def test_repository_excerpt_rejects_resolved_path_escape(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    link = root / "link.txt"
    link.write_text("not actually followed", encoding="utf-8")
    original_resolve = Path.resolve

    def resolve_with_escape(path, *args, **kwargs):
        if path == link:
            return outside
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_with_escape)
    with pytest.raises(RepositoryInspectionError, match="outside the repository"):
        read_repository_excerpt(root, "link.txt", ["link.txt"], start_line=1, end_line=1)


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


def test_repo_search_excerpt_and_handoff_vertical_slice(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "relay-test@example.invalid")
    _git(root, "config", "user.name", "Relay Test")
    body = "def rollback_release(backup):\n    restore_backup(backup)\n"
    (root / "rollback.py").write_text(body, encoding="utf-8")
    _git(root, "add", "rollback.py")
    _git(root, "commit", "--quiet", "-m", "initial")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as setup:
        setup.add(Project(name="Repo MVP"))
        setup.commit()
    monkeypatch.setattr("relay.cli.main.initialize_database", lambda: None)
    monkeypatch.setattr("relay.cli.main.get_session_factory", lambda: lambda: Session(engine))
    runner = CliRunner()

    inspected = runner.invoke(app, ["repo", "inspect", str(root), "--project", "Repo MVP"])
    assert inspected.exit_code == 0, inspected.output
    search = runner.invoke(
        app, ["repo", "search", "Implement rollback backup safety", "--project", "Repo MVP"]
    )
    assert search.exit_code == 0, search.output
    assert "rollback.py" in search.output
    assert "content: backup, rollback" in search.output
    assert "restore_backup" not in search.output

    selected = runner.invoke(
        app, ["repo", "excerpt", "rollback.py", "--project", "Repo MVP", "--lines", "1:2"]
    )
    assert selected.exit_code == 0, selected.output
    assert "saved locally" in selected.output

    recorded_test = runner.invoke(app, [
        "repo", "test-result", "pytest -q", "--project", "Repo MVP",
        "--exit-code", "0", "--summary", "160 passed", "--evidence-ref", "test-output.txt",
        "--task", "Implement rollback safety",
    ])
    assert recorded_test.exit_code == 0, recorded_test.output
    assert "Relay did not execute or independently verify" in recorded_test.output

    handoff = runner.invoke(
        app, ["handoff", "--project", "Repo MVP", "--task", "Implement rollback safety"]
    )
    assert handoff.exit_code == 0, handoff.output
    assert "## Selected repository excerpts" in handoff.output
    assert "restore_backup(backup)" in handoff.output
    assert "User-recorded test results (not independently verified by Relay)" in handoff.output
    assert "160 passed" in handoff.output
    assert "did not run tests" in handoff.output
    with Session(engine) as session:
        saved = session.scalar(select(RepositoryExcerpt))
        assert saved is not None
        assert saved.content == body.rstrip()
        assert saved.file_hash == hashlib.sha256((root / "rollback.py").read_bytes()).hexdigest()
        assert saved.excerpt_hash == hashlib.sha256(body.rstrip().encode()).hexdigest()
        result = session.scalar(select(RepositoryTestResult))
        assert result is not None
        assert result.exit_code == 0
    engine.dispose()


def test_repo_excerpt_requires_refresh_after_repository_changes(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "relay-test@example.invalid")
    _git(root, "config", "user.name", "Relay Test")
    (root / "rollback.py").write_text("rollback()\n", encoding="utf-8")
    _git(root, "add", "rollback.py")
    _git(root, "commit", "--quiet", "-m", "initial")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as setup:
        setup.add(Project(name="Repo stale snapshot"))
        setup.commit()
    monkeypatch.setattr("relay.cli.main.initialize_database", lambda: None)
    monkeypatch.setattr("relay.cli.main.get_session_factory", lambda: lambda: Session(engine))
    runner = CliRunner()
    inspected = runner.invoke(app, ["repo", "inspect", str(root), "--project", "Repo stale snapshot"])
    assert inspected.exit_code == 0, inspected.output
    (root / "rollback.py").write_text("rollback(changed=True)\n", encoding="utf-8")

    selected = runner.invoke(
        app,
        ["repo", "excerpt", "rollback.py", "--project", "Repo stale snapshot", "--lines", "1:1"],
    )

    assert selected.exit_code != 0
    assert "Repository changed since the latest inspection" in selected.output
    engine.dispose()
