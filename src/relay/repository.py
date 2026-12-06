"""Read-only repository evidence collection."""

from dataclasses import dataclass
import hashlib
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


@dataclass(frozen=True)
class RepositoryFileInspection:
    file_path: str
    content_hash: str
    size_bytes: int
    line_count: int
    start_line: int | None = None
    end_line: int | None = None


MAX_REPOSITORY_FILE_BYTES = 2 * 1024 * 1024
_SENSITIVE_FILE_NAMES = frozenset(
    {
        "id_rsa", "id_ed25519", "credentials", "credentials.json", "secrets.json",
        ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    }
)
_SENSITIVE_SUFFIXES = frozenset({".key", ".p12", ".pfx", ".pem"})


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


def inspect_repository_file(
    repository_root: Path,
    relative_path: str,
    indexed_files: tuple[str, ...] | list[str],
    *,
    start_line: int | None = None,
    end_line: int | None = None,
) -> RepositoryFileInspection:
    """Fingerprint one selected text file; never return or persist its content."""
    relative = Path(relative_path)
    if not relative_path.strip() or relative.is_absolute() or ".." in relative.parts:
        raise RepositoryInspectionError("Select a relative file path inside the repository.")
    normalized = relative.as_posix()
    if normalized not in indexed_files:
        raise RepositoryInspectionError(
            "File is not in the latest repository inventory; run 'repo inspect' again first."
        )

    basename = relative.name.casefold()
    if (
        basename == ".env"
        or (basename.startswith(".env.") and basename != ".env.example")
        or basename.startswith("secrets.")
        or basename in _SENSITIVE_FILE_NAMES
        or relative.suffix.casefold() in _SENSITIVE_SUFFIXES
    ):
        raise RepositoryInspectionError("Relay will not inspect a file commonly used to store credentials.")

    root = repository_root.resolve(strict=True)
    try:
        selected = (root / relative).resolve(strict=True)
        selected.relative_to(root)
    except (OSError, ValueError) as exc:
        raise RepositoryInspectionError("Selected file is missing or resolves outside the repository.") from exc
    if not selected.is_file():
        raise RepositoryInspectionError("Selected repository path must be a file.")
    try:
        with selected.open("rb") as stream:
            content = stream.read(MAX_REPOSITORY_FILE_BYTES + 1)
    except OSError as exc:
        raise RepositoryInspectionError("Selected file could not be read.") from exc
    if len(content) > MAX_REPOSITORY_FILE_BYTES:
        raise RepositoryInspectionError("Selected file exceeds Relay's 2 MiB evidence limit.")
    if b"\0" in content:
        raise RepositoryInspectionError("Selected file appears to be binary; only UTF-8 text is supported.")
    try:
        decoded = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RepositoryInspectionError("Selected file is not valid UTF-8 text.") from exc

    line_count = len(decoded.splitlines())
    if (start_line is None) != (end_line is None):
        raise RepositoryInspectionError("Provide both start and end lines.")
    if start_line is not None and (
        start_line < 1 or end_line < start_line or end_line > line_count
    ):
        raise RepositoryInspectionError(
            f"Line range must be within 1..{line_count} and start before end."
        )

    return RepositoryFileInspection(
        file_path=normalized,
        content_hash=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        line_count=line_count,
        start_line=start_line,
        end_line=end_line,
    )
