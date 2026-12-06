"""Read-only repository evidence collection."""

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess


class RepositoryInspectionError(ValueError):
    """A repository could not be safely inspected."""


@dataclass(frozen=True)
class RepositoryInspection:
    path: Path
    head_commit: str
    branch: str | None
    changed_files: tuple[str, ...]
    files: tuple[str, ...]


def _git(path: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            [
                "git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                "-C", str(path), *args,
            ],
            check=False,
            capture_output=True,
            timeout=10,
            shell=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepositoryInspectionError(f"Could not run the read-only Git query: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RepositoryInspectionError(detail or "Git query failed.")
    return result.stdout


def inspect_repository(path: Path) -> RepositoryInspection:
    """Collect commit, branch, working-tree changes, and non-ignored file paths."""
    try:
        selected = path.expanduser().resolve(strict=True)
    except OSError as exc:
        raise RepositoryInspectionError(f"Repository path does not exist: {path}") from exc
    if not selected.is_dir():
        raise RepositoryInspectionError("Repository path must be a directory.")

    root_text = _git(selected, "rev-parse", "--show-toplevel").decode("utf-8", errors="strict").strip()
    root = Path(root_text).resolve()
    if selected != root:
        raise RepositoryInspectionError(f"Select the repository root: {root}")

    head = _git(selected, "rev-parse", "--verify", "HEAD").decode("ascii", errors="strict").strip()
    try:
        branch_text = _git(selected, "symbolic-ref", "--quiet", "--short", "HEAD").decode("utf-8", errors="replace").strip()
        branch = branch_text or None
    except RepositoryInspectionError:
        branch = None  # Detached HEAD has no symbolic branch name.
    status = _git(selected, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    changed = []
    records = status.split(b"\0")
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        # Porcelain v1 rename/copy records have a second NUL-delimited path.
        path_bytes = record[3:]
        changed.append(path_bytes.decode("utf-8", errors="surrogateescape"))
        if record[:2] and (b"R" in record[:2] or b"C" in record[:2]):
            index += 1

    file_bytes = _git(selected, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    files = tuple(
        item.decode("utf-8", errors="surrogateescape")
        for item in file_bytes.split(b"\0") if item
    )
    return RepositoryInspection(selected, head, branch, tuple(changed), files)
