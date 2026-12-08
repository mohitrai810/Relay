
import hashlib
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys
import unicodedata

import typer
from sqlalchemy import and_, delete, func, select
from sqlalchemy.exc import IntegrityError

from relay.database import get_session_factory, initialize_database
from relay.config import get_data_dir
from relay.compiler import compile_handoff
from relay.chatgpt_export import ChatGPTExportError, import_chatgpt_export
from relay.chatgpt_transcript import (
    MAX_TRANSCRIPT_BYTES,
    ChatGPTTranscriptError,
    import_chatgpt_transcript,
    import_chatgpt_transcript_data,
    import_labeled_transcript,
    import_labeled_transcript_data,
    write_prepared_transcript,
)
from relay.fetcher import FetchError, fetch_shared_page
from relay.models import (
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionBatch,
    ExtractionRun,
    ExtractionScan,
    Project,
    ProjectAssertion,
    AssertionSupersession,
    RepositorySnapshot,
    RepositoryFileEvidence,
    RepositoryExcerpt,
    RepositoryTestResult,
    SourceSnapshot,
)


def _configure_console_encoding() -> None:
    """Keep Windows legacy consoles from crashing on Unicode project text."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


_configure_console_encoding()


def _echo_user_text(value: str) -> None:
    """Write user supplied text without failing on a legacy console encoding."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    typer.echo(value.encode(encoding, errors="replace").decode(encoding))
from relay.temporal import evidence_timing, timestamp_label
from relay.repository import (
    RepositoryInspectionError,
    inspect_repository,
    inspect_repository_file,
    read_repository_excerpt,
    search_repository_files,
)
from relay.memory import (
    create_assertion,
    find_conflict_candidates,
    extract_proposals,
    review_assertion,
    update_assertion_state,
    supersede_assertion,
    correct_assertion,
    delete_assertion,
)
from relay.llm_extraction import (
    LLMExtractionError,
    extract_llm_proposals,
    list_huggingface_free_models,
    list_openrouter_free_models,
)
from relay.extraction_eval import build_extraction_fixture, write_extraction_fixture
from relay.normalization import persist_normalized_conversation
from relay.provider_parsers.base import ProviderParseError
from relay.provider_parsers.registry import get_adapter_for_url
from relay.sources import detect_source_url

app = typer.Typer(
    name="relay",
    help="Relay: your AI project continuity engine.",
)

project_app = typer.Typer(help="Manage Relay projects.")
app.add_typer(project_app, name="project")

source_app = typer.Typer(help="Manage conversation share links.")
app.add_typer(source_app, name="source")

conversation_app = typer.Typer(help="Inspect imported conversations.")
app.add_typer(conversation_app, name="conversation")

memory_app = typer.Typer(help="Manage reviewable project memory.")
app.add_typer(memory_app, name="memory")

repo_app = typer.Typer(help="Inspect local repositories without changing them.")
app.add_typer(repo_app, name="repo")


@app.callback()
def main():
    """Relay project continuity CLI."""
    pass


@app.command()
def hello():
    """Check that Relay is running."""
    typer.echo("Relay is alive. Your project continuity starts here.")


@app.command()
def version():
    """Show the Relay version."""
    from importlib.metadata import PackageNotFoundError, version as package_version

    try:
        current = package_version("relay-context")
    except PackageNotFoundError:
        current = "0.1.0"
    typer.echo(f"Relay v{current}")


@source_app.command("detect")
def detect_source(url: str):
    """Check whether an HTTPS conversation share URL is recognized."""
    match = detect_source_url(url)
    if match is None:
        raise typer.BadParameter(
            "Unsupported share URL. Use an HTTPS ChatGPT, Claude, or Gemini "
            "share link on a recognized host and /share/ path."
        )

    typer.echo(f"Provider: {match.platform}")
    typer.echo(f"Host: {match.canonical_host}")
    adapter = get_adapter_for_url(url)
    if adapter is None:
        typer.echo("Parser: unavailable; URL recognition does not mean transcript import is supported.")
    else:
        typer.echo(f"Parser: {adapter.parser_version}")
    typer.echo("Status: recognized; link availability has not been checked.")


def _find_project(session, project_ref: str) -> Project | None:
    return session.scalar(
        select(Project).where(
            (Project.id == project_ref) | (Project.name == project_ref)
        )
    )


@source_app.command("add")
def add_source(
    urls: list[str] = typer.Argument(..., help="One or more supported share URLs."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Save one or more recognized share links to a project without fetching them."""
    validated: list[tuple[str, str]] = []
    seen: set[str] = set()
    for url in urls:
        cleaned_url = url.strip()
        if not cleaned_url:
            raise typer.BadParameter("Share URLs cannot be empty.")
        if len(cleaned_url) > 2048:
            raise typer.BadParameter("Share URL must be 2048 characters or less.")
        match = detect_source_url(cleaned_url)
        if match is None:
            raise typer.BadParameter(
                f"Unsupported share URL '{cleaned_url}'. Use an HTTPS ChatGPT, Claude, "
                "or Gemini share link on a recognized host and /share/ path."
            )
        if cleaned_url not in seen:
            validated.append((cleaned_url, match.platform))
            seen.add(cleaned_url)

    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")

        added: list[ConversationSource] = []
        already_saved: list[ConversationSource] = []
        for cleaned_url, platform in validated:
            existing = session.scalar(
                select(ConversationSource).where(
                    ConversationSource.project_id == target.id,
                    ConversationSource.source_url == cleaned_url,
                )
            )
            if existing is not None:
                already_saved.append(existing)
                continue
            source = ConversationSource(
                project_id=target.id,
                platform=platform,
                source_url=cleaned_url,
            )
            session.add(source)
            added.append(source)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise typer.BadParameter(
                "A source was added to this project concurrently. Retry the command; "
                "existing links will be deduplicated."
            )

        for source in added:
            adapter = get_adapter_for_url(source.source_url)
            parser_state = adapter.parser_version if adapter else "unavailable"
            typer.echo(
                f"Source saved: {source.id} ({source.platform}; parser {parser_state}) "
                f"{source.source_url}"
            )
        for source in already_saved:
            typer.echo(f"Source already saved: {source.id} ({source.platform}) {source.source_url}")
        typer.echo(
            f"Sources: {len(added)} new, {len(already_saved)} already saved; "
            "saved links remain pending and were not fetched."
        )


@source_app.command("list")
def list_sources(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """List saved share links for a project."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        sources = session.scalars(
            select(ConversationSource)
            .where(ConversationSource.project_id == target.id)
            .order_by(ConversationSource.added_at)
        ).all()
        if not sources:
            typer.echo(f"No sources saved for {target.name}.")
            return
        for source in sources:
            typer.echo(
                f"{source.platform}  {source.source_url}  [{source.status}]  "
                f"ID: {source.id}"
            )
            if source.last_checked_at:
                typer.echo(f"  Last checked: {source.last_checked_at.isoformat()}")
            if source.last_error:
                typer.echo(f"  Last error: {source.last_error}")


def _delete_source_data(session, source: ConversationSource) -> None:
    """Delete a source and all locally derived transcript and memory data."""
    conversation_ids = session.scalars(
        select(Conversation.id).where(Conversation.source_id == source.id)
    ).all()
    message_ids = session.scalars(
        select(ConversationMessage.id).where(
            ConversationMessage.conversation_id.in_(conversation_ids)
        )
    ).all() if conversation_ids else []
    if message_ids:
        batches = session.scalars(
            select(ExtractionBatch)
            .join(ExtractionRun, ExtractionBatch.run_id == ExtractionRun.id)
            .where(ExtractionRun.project_id == source.project_id)
        ).all()
        affected_run_ids = {
            batch.run_id for batch in batches
            if set(batch.message_ids_json or []) & set(message_ids)
        }
        if affected_run_ids:
            # Batch metadata contains message IDs; remove the containing run so
            # source deletion leaves no dangling provenance or partial counts.
            session.execute(delete(ExtractionBatch).where(
                ExtractionBatch.run_id.in_(affected_run_ids)
            ))
            session.execute(delete(ExtractionRun).where(
                ExtractionRun.id.in_(affected_run_ids)
            ))
    assertion_ids = session.scalars(
        select(ProjectAssertion.id).where(
            ProjectAssertion.evidence_message_id.in_(message_ids)
        )
    ).all() if message_ids else []
    if assertion_ids:
        session.execute(delete(AssertionSupersession).where(
            (AssertionSupersession.old_assertion_id.in_(assertion_ids))
            | (AssertionSupersession.replacement_assertion_id.in_(assertion_ids))
        ))
        session.execute(delete(ProjectAssertion).where(ProjectAssertion.id.in_(assertion_ids)))
    if message_ids:
        session.execute(delete(ExtractionScan).where(ExtractionScan.message_id.in_(message_ids)))
        session.execute(delete(ConversationMessage).where(ConversationMessage.id.in_(message_ids)))
    if conversation_ids:
        session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
    session.execute(delete(SourceSnapshot).where(SourceSnapshot.source_id == source.id))
    session.delete(source)


@source_app.command("delete")
def delete_source(
    source_id: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    yes: bool = typer.Option(False, "--yes", help="Confirm deletion without a prompt."),
):
    """Delete a saved source, its snapshot, transcript, and transcript-derived memory."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        source = session.scalar(select(ConversationSource).where(
            ConversationSource.id == source_id,
            ConversationSource.project_id == target.id,
        ))
        if source is None:
            raise typer.BadParameter(f"No source '{source_id}' in project '{target.name}'.")
        if not yes:
            typer.confirm(
                f"Delete source {source.id} and its local snapshot, transcript, and derived memory?",
                abort=True,
            )
        _delete_source_data(session, source)
        session.commit()
    typer.echo(f"Source deleted: {source_id}")


@source_app.command("fetch")
def fetch_sources(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Fetch saved share pages with bounded, verified HTTPS; do not parse them."""
    _fetch_sources(project)


def _fetch_sources(project: str, source_ids: set[str] | None = None):
    initialize_database()
    Session = get_session_factory()
    failures = 0
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        query = select(ConversationSource).where(ConversationSource.project_id == target.id)
        if source_ids is not None:
            query = query.where(ConversationSource.id.in_(source_ids))
        sources = session.scalars(query.order_by(ConversationSource.added_at)).all()
        if not sources:
            message = (
                f"No parser-supported sources to import for {target.name}."
                if source_ids is not None
                else f"No sources saved for {target.name}."
            )
            typer.echo(message)
            return

        for source in sources:
            source_id = source.id
            try:
                page = fetch_shared_page(source.source_url)
                snapshot = session.get(SourceSnapshot, source.id)
                if snapshot is None:
                    snapshot = SourceSnapshot(source_id=source.id)
                    session.add(snapshot)
                snapshot.content_type = page.content_type
                snapshot.content_hash = hashlib.sha256(page.body).hexdigest()
                snapshot.body = page.body
                source.status = "fetched"
                source.last_checked_at = datetime.now(timezone.utc)
                source.last_error = None
                session.commit()
                typer.echo(
                    f"Fetched {source.platform} source {source.id} "
                    f"({len(page.body)} bytes; HTML archived locally, not parsed)."
                )
            except FetchError as exc:
                session.rollback()
                failed_source = session.get(ConversationSource, source_id)
                if failed_source is not None:
                    failed_source.status = "fetch_failed"
                    failed_source.last_checked_at = datetime.now(timezone.utc)
                    failed_source.last_error = str(exc)[:2000]
                    session.commit()
                failures += 1
                typer.echo(f"Could not fetch {source_id}: {exc}", err=True)
    if failures:
        raise typer.Exit(code=1)


@source_app.command("parse")
def parse_sources(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Parse saved snapshots into normalized conversations when supported."""
    _parse_sources(project)


def _parse_sources(project: str, source_ids: set[str] | None = None):
    initialize_database()
    Session = get_session_factory()
    failures = 0
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        query = select(ConversationSource).where(ConversationSource.project_id == target.id)
        if source_ids is not None:
            query = query.where(ConversationSource.id.in_(source_ids))
        sources = session.scalars(query.order_by(ConversationSource.added_at)).all()
        if not sources:
            message = (
                f"No parser-supported sources to import for {target.name}."
                if source_ids is not None
                else f"No sources saved for {target.name}."
            )
            typer.echo(message)
            return

        for source in sources:
            snapshot = session.get(SourceSnapshot, source.id)
            if snapshot is None:
                failures += 1
                typer.echo(f"Source {source.id} has no fetched snapshot; run 'source fetch'.")
                continue
            adapter = get_adapter_for_url(source.source_url)
            if adapter is None or adapter.platform != source.platform:
                failures += 1
                typer.echo(
                    f"No verified parser is registered for {source.platform} "
                    f"source {source.id}.",
                    err=True,
                )
                continue
            source_id = source.id
            try:
                normalized = adapter.parse(snapshot.body)
                conversation, changed = persist_normalized_conversation(
                    session, source, normalized, snapshot.content_hash,
                    parser_version=adapter.parser_version,
                )
                source.last_error = None
                session.commit()
                state = "imported" if changed else "already current"
                typer.echo(
                    f"Conversation {state}: {conversation.id} "
                    f"({len(normalized.messages)} messages, {source.platform})."
                )
            except ProviderParseError as exc:
                session.rollback()
                failed_source = session.get(ConversationSource, source_id)
                if failed_source is not None:
                    failed_source.status = "parse_failed"
                    failed_source.last_error = f"Parse failed: {exc}"[:2000]
                    session.commit()
                failures += 1
                typer.echo(f"Could not parse source {source.id}: {exc}", err=True)
    if failures:
        raise typer.Exit(code=1)


@source_app.command("import")
def import_sources(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Fetch and parse only links with a registered provider parser."""
    initialize_database()
    Session = get_session_factory()
    supported_ids: set[str] = set()
    unsupported: list[ConversationSource] = []
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        sources = session.scalars(
            select(ConversationSource)
            .where(ConversationSource.project_id == target.id)
            .order_by(ConversationSource.added_at)
        ).all()
        if not sources:
            typer.echo(f"No sources saved for {target.name}.")
            return
        for source in sources:
            adapter = get_adapter_for_url(source.source_url)
            if adapter is None or adapter.platform != source.platform:
                unsupported.append(source)
            else:
                supported_ids.add(source.id)

    for source in unsupported:
        typer.echo(
            f"Skipping {source.platform} source {source.id}: no verified parser is "
            "registered, so the link was not fetched. Use an available local import path."
        )
    if not supported_ids:
        typer.echo("No saved links have a registered parser; no network requests were made.", err=True)
        raise typer.Exit(code=1)
    try:
        _fetch_sources(project, supported_ids)
    except typer.Exit as exc:
        typer.echo(
            "Import stopped after fetch failures; review source statuses and retry.",
            err=True,
        )
        raise typer.Exit(code=exc.exit_code or 1) from exc
    _parse_sources(project, supported_ids)


@conversation_app.command("list")
def list_conversations(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """List normalized conversations saved for a project."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        conversations = session.scalars(
            select(Conversation)
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(ConversationSource.project_id == target.id)
            .order_by(Conversation.imported_at.desc())
        ).all()
        if not conversations:
            typer.echo(f"No parsed conversations for {target.name}.")
            return
        for conversation in conversations:
            count = session.scalar(
                select(func.count()).select_from(ConversationMessage).where(
                    ConversationMessage.conversation_id == conversation.id
                )
            )
            title = conversation.title or "Untitled conversation"
            typer.echo(f"{title}  [{conversation.id}]  {count} messages")


@conversation_app.command("search")
def search_conversations(
    query: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    limit: int = typer.Option(20, "--limit", min=1, max=100, help="Maximum matches to show."),
):
    """Find project messages containing every search term and show their evidence IDs."""
    terms = list(dict.fromkeys(re.findall(r"[\w]+", query, flags=re.UNICODE)))
    if not terms:
        raise typer.BadParameter("Search query must contain at least one word.")
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        predicates = [ConversationMessage.content.contains(term, autoescape=True) for term in terms]
        matches = session.execute(
            select(ConversationMessage, Conversation)
            .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(ConversationSource.project_id == target.id, and_(*predicates))
            .order_by(Conversation.imported_at.desc(), ConversationMessage.sequence)
            .limit(limit)
        ).all()
        if not matches:
            typer.echo(f"No messages in {target.name} contain all search terms.")
            return
        for message, conversation in matches:
            title = conversation.title or "Untitled conversation"
            snippet = " ".join(message.content.split())
            if len(snippet) > 240:
                snippet = snippet[:237].rstrip() + "..."
            typer.echo(
                f"{title}  [{conversation.id}]  {message.role}  "
                f"message={message.id}\n  {snippet}"
            )


@conversation_app.command("import-chatgpt-json")
def import_chatgpt_json(
    path: Path,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Import a ChatGPT JSON file or extracted export folder offline."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            stats = import_chatgpt_export(path, session, target)
            session.commit()
        except ChatGPTExportError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"ChatGPT export imported offline: {stats.created} new, {stats.updated} updated, "
        f"{stats.unchanged} unchanged conversations; {stats.messages} messages written; "
        f"{stats.skipped} empty/non-text conversations skipped."
    )


@conversation_app.command("import-chatgpt-transcript")
def import_chatgpt_transcript_text(
    path: str,
    source_url: str = typer.Option(..., "--source-url", help="The ChatGPT share URL for provenance."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Import a copied transcript file, or read UTF-8 text from stdin when PATH is '-'."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            if path == "-":
                stdin_text = sys.stdin.read(MAX_TRANSCRIPT_BYTES + 1)
                stats = import_chatgpt_transcript_data(
                    stdin_text.encode("utf-8"), source_url, session, target
                )
            else:
                stats = import_chatgpt_transcript(Path(path), source_url, session, target)
            session.commit()
        except ChatGPTTranscriptError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"ChatGPT transcript imported locally: {stats.created} new, {stats.updated} updated, "
        f"{stats.unchanged} unchanged conversations; {stats.messages} messages written."
    )


@conversation_app.command("import-transcript")
def import_labeled_transcript_text(
    path: str,
    source_url: str = typer.Option(..., "--source-url", help="Recognized share URL for provenance."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Import a local or piped transcript with standalone User:/Assistant: labels."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            if path == "-":
                text = sys.stdin.read(MAX_TRANSCRIPT_BYTES + 1)
                stats = import_labeled_transcript_data(
                    text.encode("utf-8"), source_url, session, target
                )
            else:
                stats = import_labeled_transcript(Path(path), source_url, session, target)
            session.commit()
        except ChatGPTTranscriptError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"Transcript imported locally: {stats.created} new, {stats.updated} updated, "
        f"{stats.unchanged} unchanged conversations; {stats.messages} messages written."
    )


@conversation_app.command("prepare-transcript")
def prepare_copied_transcript_file(
    path: str = typer.Argument("-", help="Copied page text file, or '-' to read standard input."),
    source_url: str = typer.Option(..., "--source-url", help="Recognized share URL for provenance."),
    output: Path = typer.Option(..., "--output", help="New labeled transcript file to create."),
):
    """Turn copied share-page text into a reviewable, role-labeled transcript file."""
    try:
        if path == "-":
            copied_text = sys.stdin.read(MAX_TRANSCRIPT_BYTES + 1).encode("utf-8")
        else:
            input_path = Path(path)
            if not input_path.is_file():
                raise ChatGPTTranscriptError("Copied page text path must point to a local file.")
            if input_path.stat().st_size > MAX_TRANSCRIPT_BYTES:
                raise ChatGPTTranscriptError("Copied page text exceeds the 10 MiB import limit.")
            copied_text = input_path.read_bytes()
        messages = write_prepared_transcript(copied_text, source_url, output)
    except (ChatGPTTranscriptError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Labeled transcript created: {output} ({messages} messages). Review it before import.")


@conversation_app.command("show")
def show_conversation(
    conversation_id: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Show one conversation and its message evidence IDs."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        conversation = session.scalar(
            select(Conversation)
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(
                Conversation.id == conversation_id,
                ConversationSource.project_id == target.id,
            )
        )
        if conversation is None:
            raise typer.BadParameter(
                f"Conversation '{conversation_id}' was not found in project '{target.name}'."
            )
        source = session.get(ConversationSource, conversation.source_id)
        typer.echo(conversation.title or "Untitled conversation")
        typer.echo(f"Provider: {source.platform}")
        typer.echo(
            f"Parser version: {conversation.parser_version or 'not recorded (legacy import)'}"
        )
        typer.echo(f"Source: {source.source_url}")
        typer.echo(f"Content hash: {conversation.content_hash}")
        messages = session.scalars(
            select(ConversationMessage)
            .where(ConversationMessage.conversation_id == conversation.id)
            .order_by(ConversationMessage.sequence)
        ).all()
        for message in messages:
            typer.echo(f"\n[{message.sequence}] {message.role}  message={message.id}")
            if message.provider_message_id:
                typer.echo(f"Provider message: {message.provider_message_id}")
            if message.parent_provider_message_id:
                typer.echo(f"Parent message: {message.parent_provider_message_id}")
            typer.echo(message.content)


@memory_app.command("add")
def add_memory(
    kind: str = typer.Option(..., "--kind", help="decision, constraint, task, failure, claim, question, or fact."),
    text: str = typer.Option(..., "--text", help="The project memory statement."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    origin: str = typer.Option("user", "--origin", help="user, conversation, repository, or test."),
    evidence_message: str | None = typer.Option(None, "--evidence-message", help="Imported message ID."),
    evidence_ref: str | None = typer.Option(None, "--evidence-ref", help="Repository path or test reference."),
):
    """Add user-confirmed memory or an evidence-backed proposal."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            assertion = create_assertion(
                session,
                target,
                kind=kind,
                content=text,
                origin=origin,
                evidence_message_id=evidence_message,
                evidence_ref=evidence_ref,
            )
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(f"Memory item saved: {assertion.id}")
        typer.echo(f"Status: {assertion.status}; origin: {assertion.origin}")


@memory_app.command("list")
def list_memory(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    status: str | None = typer.Option(None, "--status", help="Optional status filter."),
):
    """List project memory with status and provenance."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        query = select(ProjectAssertion).where(ProjectAssertion.project_id == target.id)
        if status:
            query = query.where(ProjectAssertion.status == status)
        assertions = session.scalars(query.order_by(ProjectAssertion.created_at)).all()
        if not assertions:
            typer.echo(f"No memory items for {target.name}.")
            return
        for item in assertions:
            line = f"{item.kind} [{item.status}] {item.content}"
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            typer.echo(line.encode(encoding, errors="replace").decode(encoding))
            typer.echo(f"  ID: {item.id}; origin: {item.origin}; confirmed: {item.user_confirmed}")
            typer.echo(
                f"  Implementation: {item.implementation_state}; validation: {item.validation_state}"
            )
            if item.evidence_message_id:
                evidence_message = session.get(ConversationMessage, item.evidence_message_id)
                speaker = f" ({evidence_message.role})" if evidence_message else ""
                _echo_user_text(f"  Evidence message{speaker}: {item.evidence_message_id}")
                timing = evidence_timing(session, item)
                _echo_user_text(
                    f"  Source message time: {timestamp_label(timing.message_at)}; "
                    f"imported into Relay: {timestamp_label(timing.imported_at)}"
                )
            else:
                typer.echo(
                    f"  Source event time: unknown; recorded in Relay: "
                    f"{timestamp_label(item.created_at)}"
                )
            if item.evidence_ref:
                typer.echo(f"  Evidence reference: {item.evidence_ref}")
            if item.implementation_ref:
                typer.echo(f"  Implementation evidence: {item.implementation_ref}")
            if item.validation_ref:
                typer.echo(f"  Validation evidence: {item.validation_ref}")
            supersession = session.get(AssertionSupersession, item.id)
            if supersession:
                typer.echo(f"  Superseded by: {supersession.replacement_assertion_id}")


@memory_app.command("timeline")
def show_memory_timeline(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    status: str | None = typer.Option(None, "--status", help="Optional status filter."),
):
    """Review memory by source message time, keeping import time separate."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        query = select(ProjectAssertion).where(ProjectAssertion.project_id == target.id)
        if status:
            query = query.where(ProjectAssertion.status == status)
        items = session.scalars(query).all()
        rows = []
        for item in items:
            timing = evidence_timing(session, item)
            rows.append((timestamp_label(timing.message_at), item, timing))
        rows.sort(key=lambda row: (row[0] == "unknown", row[0], row[1].created_at.isoformat()))
        if not rows:
            typer.echo(f"No memory items for {target.name}.")
            return
        typer.echo(
            f"Memory timeline for {target.name}. Source event time sorts dated items; "
            "Relay import/record time never determines which statement is current."
        )
        for source_time, item, timing in rows:
            quality = "source timestamp unknown" if source_time == "unknown" else "source timestamped"
            typer.echo(f"\n{source_time} [{quality}] {item.kind} [{item.status}] {item.content}")
            typer.echo(f"  ID: {item.id}; source message: {item.evidence_message_id or 'none'}")
            typer.echo(f"  Imported into Relay: {timestamp_label(timing.imported_at)}")
            typer.echo(f"  Memory recorded in Relay: {timestamp_label(item.created_at)}")
            if source_time == "unknown":
                typer.echo("  Currentness cannot be inferred from import order; review the source or supersede explicitly.")


@memory_app.command("extract")
def extract_memory(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    include_assistant: bool = typer.Option(
        False,
        "--include-assistant",
        help="Also propose candidates from assistant replies; these remain unreviewed.",
    ),
):
    """Propose candidate memory from imported user messages for human review."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        proposals = extract_proposals(
            session, target, include_assistant=include_assistant
        )
        session.commit()
        typer.echo(
            f"Proposed {len(proposals)} memory item(s); none were accepted automatically."
        )
        for item in proposals:
            # Windows PowerShell may expose a CP1252 stdout. Proposal text is
            # user data and can contain Unicode punctuation; never let display
            # encoding turn a successful extraction into a CLI failure.
            line = f"{item.kind} [{item.id}]: {item.content}"
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            typer.echo(line.encode(encoding, errors="replace").decode(encoding))


@memory_app.command("extract-llm")
def extract_memory_llm(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    provider: str = typer.Option(..., "--provider", help="openai, huggingface, or openrouter."),
    model: str = typer.Option("", "--model", help="Provider model ID; OpenRouter defaults to its free router."),
    include_assistant: bool = typer.Option(
        False, "--include-assistant", help="Also send assistant messages for extraction."
    ),
    confirm_external: bool = typer.Option(
        False,
        "--confirm-external",
        help="Confirm sending new project messages to the selected provider.",
    ),
):
    """Send new messages to an explicitly selected LLM and save cited proposals."""
    if provider not in {"openai", "huggingface", "openrouter"}:
        raise typer.BadParameter("Provider must be 'openai', 'huggingface', or 'openrouter'.")
    model = model.strip() or ("openrouter/free" if provider == "openrouter" else "")
    if not model:
        raise typer.BadParameter("Pass --model for OpenAI and Hugging Face providers.")
    if not confirm_external:
        raise typer.BadParameter(
            "This sends new conversation text to the selected external provider. "
            "Review your data and rerun with --confirm-external to continue."
        )
    token_name = {
        "openai": "OPENAI_API_KEY",
        "huggingface": "HF_TOKEN",
        "openrouter": "OPENROUTER_API_KEY",
    }[provider]
    token = os.environ.get(token_name, "").strip()
    if not token:
        raise typer.BadParameter(f"Set {token_name} in your local environment; never paste it into chat.")
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            result = extract_llm_proposals(
                session,
                target,
                provider=provider,
                model=model.strip(),
                token=token,
                include_assistant=include_assistant,
            )
        except LLMExtractionError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        session.commit()
    typer.echo(
        f"LLM extraction {result.status} with {provider}/{model}; scanned "
        f"{result.messages_scanned} new message(s) in {result.batches} batch(es)."
    )
    typer.echo(f"Run ID: {result.run_id}")
    typer.echo(f"Proposed {len(result.proposals)} evidence-checked item(s); none were accepted automatically.")
    if result.rejected_items:
        typer.echo(
            f"Skipped {result.rejected_items} model item(s) with invalid fields or source citations."
        )
    for item in result.proposals:
        typer.echo(f"{item.kind} [{item.id}]: {item.content}")


@memory_app.command("runs")
def list_memory_extraction_runs(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    limit: int = typer.Option(10, "--limit", min=1, max=50, help="Number of recent runs."),
):
    """Review recent external-model extraction and retry status."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        runs = session.scalars(
            select(ExtractionRun)
            .where(ExtractionRun.project_id == target.id)
            .order_by(ExtractionRun.started_at.desc())
            .limit(limit)
        ).all()
        if not runs:
            typer.echo(f"No LLM extraction runs for {target.name}.")
            return
        for run in runs:
            typer.echo(
                f"{run.id} [{run.status}] {run.provider}/{run.model}; "
                f"messages={run.message_count}, batches={run.batch_count}, "
                f"candidates={run.candidate_count}, rejected={run.rejected_count}"
            )
            batches = session.scalars(
                select(ExtractionBatch)
                .where(ExtractionBatch.run_id == run.id)
                .order_by(ExtractionBatch.started_at, ExtractionBatch.id)
            ).all()
            for index, batch in enumerate(batches, 1):
                detail = f", error={batch.last_error_code}" if batch.last_error_code else ""
                typer.echo(
                    f"  batch {index}: {batch.status}; messages={len(batch.message_ids_json)}, "
                    f"retry={batch.retry_count}{detail}"
                )


@memory_app.command("models")
def list_memory_models(
    provider: str = typer.Option("huggingface", "--provider", help="huggingface or openrouter."),
):
    """List currently free models that can return structured extraction output."""
    if provider not in {"huggingface", "openrouter"}:
        raise typer.BadParameter("Model discovery supports 'huggingface' and 'openrouter'.")
    token_name = "HF_TOKEN" if provider == "huggingface" else "OPENROUTER_API_KEY"
    token = os.environ.get(token_name, "").strip()
    if not token:
        raise typer.BadParameter(f"Set {token_name} locally; never paste it into chat.")
    try:
        models = (
            list_huggingface_free_models(token)
            if provider == "huggingface"
            else list_openrouter_free_models(token)
        )
    except LLMExtractionError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not models:
        typer.echo(f"No {provider} models currently meet Relay's free structured-output checks.")
        return
    typer.echo(f"Models currently listed as free with structured output on {provider} (availability may change):")
    for item in models:
        if provider == "huggingface":
            typer.echo(f"{item.model}  providers: {', '.join(item.providers)}")
        else:
            suffix = f"  context: {item.context_length}" if item.context_length else ""
            typer.echo(f"{item.model}  {item.name}{suffix}")


@memory_app.command("prepare-eval")
def prepare_memory_extraction_eval(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    output: Path | None = typer.Option(
        None, "--output", help="Optional fixture path; defaults to Relay's local studies folder."
    ),
    include_assistant: bool = typer.Option(
        False, "--include-assistant", help="Include assistant messages in this labeled dataset."
    ),
):
    """Create a private blank labeling fixture from imported project messages."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            fixture = build_extraction_fixture(
                session, target, include_assistant=include_assistant
            )
            if output is None:
                slug = re.sub(
                    r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", target.name).encode(
                        "ascii", "ignore"
                    ).decode("ascii").lower(),
                ).strip("-") or "project"
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                output = get_data_dir() / "studies" / "extraction" / f"{slug}-{stamp}.json"
            byte_count = write_extraction_fixture(fixture, output)
        except (OSError, ValueError) as exc:
            raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Private extraction labeling fixture created: {output}")
    typer.echo(f"Messages: {len(fixture['items'])}; size: {byte_count} bytes.")
    typer.echo("Label expected items in each message's 'expected' array, then score it with:")
    typer.echo(f"  python -m tools.evaluate_extraction \"{output}\"")


@memory_app.command("conflicts")
def list_memory_conflicts(
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Show possible conflicts among accepted memory without changing it."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        conflicts = find_conflict_candidates(session, target)
        if not conflicts:
            typer.echo(f"No likely conflicts found for {target.name}.")
            return
        typer.echo("Possible conflicts only; review both sources before changing memory.")
        for candidate in conflicts:
            first, second = candidate.first, candidate.second
            typer.echo(f"\n{first.kind.title()} overlap: {', '.join(candidate.shared_subject)}")
            typer.echo(f"  {first.id}: {first.content}")
            typer.echo(f"  {second.id}: {second.content}")


@memory_app.command("review")
def review_memory(
    assertion_id: str,
    status: str = typer.Option(..., "--status", help="accepted or rejected."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Explicitly accept or reject a proposed memory item."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            item = review_assertion(session, target, assertion_id, status)
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(f"Memory item {item.id}: {item.status}; user review recorded.")


@memory_app.command("state")
def set_memory_state(
    assertion_id: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    implementation_state: str | None = typer.Option(
        None,
        "--implementation-state",
        help="not_started, in_progress, claimed, artifact_found, implemented, or unknown.",
    ),
    validation_state: str | None = typer.Option(
        None, "--validation-state", help="not_run, passed, failed, or inconclusive."
    ),
    implementation_ref: str | None = typer.Option(
        None, "--implementation-ref", help="Evidence reference for artifact/implementation state."
    ),
    validation_ref: str | None = typer.Option(
        None, "--validation-ref", help="Test run, CI link, or other validation evidence."
    ),
):
    """Set implementation and validation dimensions separately from review."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            item = update_assertion_state(
                session,
                target,
                assertion_id,
                implementation_state=implementation_state,
                validation_state=validation_state,
                implementation_ref=implementation_ref,
                validation_ref=validation_ref,
            )
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(
            f"Memory item {item.id}: review={item.status}; "
            f"implementation={item.implementation_state}; validation={item.validation_state}."
        )


@memory_app.command("supersede")
def supersede_memory(
    assertion_id: str,
    replacement_id: str = typer.Option(..., "--with", help="Accepted replacement memory item ID."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Mark an accepted item as superseded by a newer accepted item."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            old, replacement = supersede_assertion(
                session, target, assertion_id, replacement_id
            )
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(
            f"Memory item {old.id} superseded by {replacement.id}; history retained."
        )


@memory_app.command("correct")
def correct_memory(
    assertion_id: str,
    text: str = typer.Option(..., "--text", help="Corrected memory statement."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Replace accepted or proposed text with a reviewed, provenance-linked correction."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            old, replacement = correct_assertion(session, target, assertion_id, text)
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(
            f"Memory item corrected: {old.id} superseded by {replacement.id}; "
            "correction accepted and history retained."
        )


@memory_app.command("delete")
def delete_memory(
    assertion_id: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    yes: bool = typer.Option(False, "--yes", help="Confirm deletion without a prompt."),
):
    """Delete one memory item while leaving its source conversation intact."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        item = session.scalar(
            select(ProjectAssertion).where(
                ProjectAssertion.id == assertion_id,
                ProjectAssertion.project_id == target.id,
            )
        )
        if item is None:
            raise typer.BadParameter(f"Memory item '{assertion_id}' was not found in this project.")
        if not yes:
            typer.confirm(
                f"Delete {item.kind} memory item {item.id}? The source conversation will remain.",
                abort=True,
            )
        try:
            deleted = delete_assertion(session, target, assertion_id)
            session.commit()
        except ValueError as exc:
            session.rollback()
            raise typer.BadParameter(str(exc)) from exc
        typer.echo(f"Memory item deleted: {deleted.id}")


@app.command("handoff")
def create_handoff(
    task: str = typer.Option(..., "--task", help="Task for the next AI session."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    budget: int = typer.Option(
        4000, "--budget", help="Content token budget; excludes provider prompt framing."
    ),
    tokenizer: str = typer.Option(
        "approx", "--tokenizer",
        help="Token count: approx (offline) or an encoding such as o200k_base/cl100k_base.",
    ),
    output: Path | None = typer.Option(None, "--output", help="Write Markdown to this path."),
    force: bool = typer.Option(False, "--force", help="Replace an existing output file."),
    provider: str | None = typer.Option(None, "--provider", help="Optional synthesis provider: openrouter, openai, or huggingface."),
    model: str = typer.Option("", "--model", help="Synthesis model; OpenRouter defaults to openrouter/free."),
    confirm_external: bool = typer.Option(False, "--confirm-external", help="Confirm sending project evidence to the selected model provider."),
):
    """Compile a deterministic handoff or synthesize one with an explicit LLM."""
    if output is not None and output.exists() and not force:
        raise typer.BadParameter(
            f"Output file already exists: {output}. Choose another path or pass --force."
        )
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            token = ""
            if provider:
                if provider not in {"openrouter", "openai", "huggingface"}:
                    raise typer.BadParameter("Provider must be openrouter, openai, or huggingface.")
                if not confirm_external:
                    raise typer.BadParameter("LLM synthesis sends task evidence externally; rerun with --confirm-external.")
                token_name = {"openrouter":"OPENROUTER_API_KEY","openai":"OPENAI_API_KEY","huggingface":"HF_TOKEN"}[provider]
                token = os.environ.get(token_name, "").strip()
                if not token: raise typer.BadParameter(f"Set {token_name} locally.")
                model = model.strip() or ("openrouter/free" if provider == "openrouter" else "")
            result = compile_handoff(session, target, task, budget, tokenizer, provider, model, token)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc

    if output is not None:
        try:
            output.write_text(result.markdown, encoding="utf-8", newline="\n")
        except OSError as exc:
            raise typer.BadParameter(f"Could not write handoff: {exc}") from exc
        typer.echo(
            f"Handoff written to {output} ({result.estimated_tokens} tokens; "
            f"{result.tokenizer})."
        )
    else:
        typer.echo(result.markdown, nl=False)


@repo_app.command("inspect")
def inspect_repo(
    path: Path,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
):
    """Record read-only Git and file-path evidence for a project."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        try:
            snapshot = inspect_repository(path)
        except RepositoryInspectionError as exc:
            raise typer.BadParameter(str(exc)) from exc
        record = RepositorySnapshot(
            project_id=target.id,
            repository_path=str(snapshot.path),
            head_commit=snapshot.head_commit,
            branch=snapshot.branch,
            changed_files=list(snapshot.changed_files),
            files=list(snapshot.files),
        )
        session.add(record)
        session.commit()
        typer.echo(f"Repository evidence recorded: {snapshot.path}")
        typer.echo(f"Branch: {snapshot.branch or '(detached HEAD)'}")
        typer.echo(f"HEAD: {snapshot.head_commit}")
        typer.echo(f"Working tree: {'dirty' if snapshot.changed_files else 'clean'}")
        typer.echo(f"Changed paths: {len(snapshot.changed_files)}; visible files: {len(snapshot.files)}")
        for file_path in snapshot.changed_files[:20]:
            typer.echo(f"  changed: {file_path}")
        if len(snapshot.changed_files) > 20:
            typer.echo(f"  ... and {len(snapshot.changed_files) - 20} more changed paths")
        typer.echo("No files were read or changed; no tests or commands from the repository were run.")


def _latest_repo_snapshot(session, project: Project) -> RepositorySnapshot:
    snapshot = session.scalar(
        select(RepositorySnapshot)
        .where(RepositorySnapshot.project_id == project.id)
        .order_by(RepositorySnapshot.inspected_at.desc())
        .limit(1)
    )
    if snapshot is None:
        raise typer.BadParameter("Run 'relay repo inspect <path>' for this project first.")
    return snapshot


def _check_repo_snapshot_current(snapshot: RepositorySnapshot) -> None:
    try:
        current = inspect_repository(Path(snapshot.repository_path))
    except RepositoryInspectionError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if (
        current.head_commit != snapshot.head_commit
        or set(current.files) != set(snapshot.files or [])
        or set(current.changed_files) != set(snapshot.changed_files or [])
    ):
        raise typer.BadParameter(
            "Repository changed since the latest inspection. Run 'relay repo inspect' again, "
            "then repeat this command."
        )


def _parse_repo_line_range(lines: str) -> tuple[int, int]:
    parts = lines.split(":")
    if len(parts) != 2 or not all(part.isdecimal() for part in parts):
        raise typer.BadParameter("Line range must use START:END with positive integers.")
    return int(parts[0]), int(parts[1])


@repo_app.command("search")
def search_repo(
    task: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    limit: int = typer.Option(20, "--limit", min=1, max=100, help="Maximum candidate paths."),
):
    """Search the inspected repository locally for task-related files."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        snapshot = _latest_repo_snapshot(session, target)
        _check_repo_snapshot_current(snapshot)
        try:
            candidates = search_repository_files(
                Path(snapshot.repository_path), task, snapshot.files or [], limit=limit
            )
        except RepositoryInspectionError as exc:
            raise typer.BadParameter(str(exc)) from exc
    if not candidates:
        typer.echo("No repository files matched the task terms.")
    else:
        typer.echo(f"Local file candidates for: {task}")
        for item in candidates:
            reasons = []
            if item.path_matches:
                reasons.append("path: " + ", ".join(item.path_matches))
            if item.content_matches:
                reasons.append("content: " + ", ".join(item.content_matches))
            typer.echo(f"{item.file_path} (score {item.score}; {'; '.join(reasons)})")
    typer.echo("Search stays local; file contents were not sent to a provider or saved by search.")


@repo_app.command("excerpt")
def record_repo_excerpt(
    file_path: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    lines: str = typer.Option(..., "--lines", help="Required inclusive line range, for example 12:24."),
):
    """Read and locally retain a bounded excerpt from a user-selected file."""
    start_line, end_line = _parse_repo_line_range(lines)
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        snapshot = _latest_repo_snapshot(session, target)
        _check_repo_snapshot_current(snapshot)
        try:
            excerpt = read_repository_excerpt(
                Path(snapshot.repository_path), file_path, snapshot.files or [],
                start_line=start_line, end_line=end_line,
            )
        except RepositoryInspectionError as exc:
            raise typer.BadParameter(str(exc)) from exc
        record = session.scalar(
            select(RepositoryExcerpt).where(
                RepositoryExcerpt.repository_snapshot_id == snapshot.id,
                RepositoryExcerpt.file_path == excerpt.file_path,
                RepositoryExcerpt.start_line == excerpt.start_line,
                RepositoryExcerpt.end_line == excerpt.end_line,
            )
        )
        if record is None:
            record = RepositoryExcerpt(
                project_id=target.id,
                repository_snapshot_id=snapshot.id,
                file_path=excerpt.file_path,
                file_hash=excerpt.file_hash,
                excerpt_hash=excerpt.excerpt_hash,
                start_line=excerpt.start_line,
                end_line=excerpt.end_line,
                content=excerpt.content,
            )
            session.add(record)
        else:
            record.file_hash = excerpt.file_hash
            record.excerpt_hash = excerpt.excerpt_hash
            record.content = excerpt.content
        session.commit()
        typer.echo(
            f"Selected excerpt saved locally: {record.file_path}:{record.start_line}-{record.end_line}"
        )
        typer.echo(f"File SHA-256: {record.file_hash}")
        typer.echo(f"Excerpt SHA-256: {record.excerpt_hash}")
        typer.echo("This excerpt may be included in task handoffs; it was not sent to an LLM.")


@repo_app.command("test-result")
def record_repo_test_result(
    command_text: str = typer.Argument(..., help="Test command that the user already ran; Relay will not run it."),
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    exit_code: int = typer.Option(..., "--exit-code", min=0, max=255),
    summary: str = typer.Option(..., "--summary", help="Short user-reported result summary."),
    evidence_ref: str = typer.Option(..., "--evidence-ref", help="Log path or other result reference."),
    task: str | None = typer.Option(None, "--task", help="Optional task this result validates."),
):
    """Record a test result the user already ran, without executing project code."""
    command_clean = command_text.strip()
    summary_clean = summary.strip()
    evidence_clean = evidence_ref.strip()
    task_clean = task.strip() if task else None
    if not command_clean or len(command_clean) > 1000:
        raise typer.BadParameter("Test command must be between 1 and 1000 characters.")
    if not summary_clean or len(summary_clean) > 1000:
        raise typer.BadParameter("Summary must be between 1 and 1000 characters.")
    if not evidence_clean or len(evidence_clean) > 2048:
        raise typer.BadParameter("Evidence reference must be between 1 and 2048 characters.")
    if task_clean is not None and len(task_clean) > 4000:
        raise typer.BadParameter("Task must be 4000 characters or less.")
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        snapshot = _latest_repo_snapshot(session, target)
        _check_repo_snapshot_current(snapshot)
        result = RepositoryTestResult(
            project_id=target.id,
            repository_snapshot_id=snapshot.id,
            task=task_clean,
            command=command_clean,
            exit_code=exit_code,
            summary=summary_clean,
            evidence_ref=evidence_clean,
        )
        session.add(result)
        session.commit()
        result_id = result.id
    outcome = "passed" if exit_code == 0 else "failed"
    typer.echo(f"User-reported test result recorded: {outcome} (exit code {exit_code}).")
    typer.echo(f"Evidence ID: {result_id}; reference: {evidence_clean}")
    typer.echo("Relay did not execute or independently verify the command.")


@repo_app.command("evidence")
def record_repo_file_evidence(
    file_path: str,
    project: str = typer.Option(..., "--project", help="Project name or ID."),
    lines: str | None = typer.Option(
        None, "--lines", help="Optional inclusive line range, for example 12:24."
    ),
):
    """Record hash-only evidence and an optional line range for a selected text file."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        snapshot = session.scalar(
            select(RepositorySnapshot)
            .where(RepositorySnapshot.project_id == target.id)
            .order_by(RepositorySnapshot.inspected_at.desc())
            .limit(1)
        )
        if snapshot is None:
            raise typer.BadParameter("Run 'repo inspect' for this project before recording file evidence.")
        start_line = end_line = None
        if lines is not None:
            parts = lines.split(":")
            if len(parts) != 2 or not all(part.isdecimal() for part in parts):
                raise typer.BadParameter("Line range must use START:END with positive integers.")
            start_line, end_line = (int(part) for part in parts)
        try:
            evidence = inspect_repository_file(
                Path(snapshot.repository_path), file_path, snapshot.files,
                start_line=start_line, end_line=end_line,
            )
        except RepositoryInspectionError as exc:
            raise typer.BadParameter(str(exc)) from exc
        record = session.scalar(
            select(RepositoryFileEvidence).where(
                RepositoryFileEvidence.repository_snapshot_id == snapshot.id,
                RepositoryFileEvidence.file_path == evidence.file_path,
            )
        )
        if record is None:
            record = RepositoryFileEvidence(
                project_id=target.id,
                repository_snapshot_id=snapshot.id,
                file_path=evidence.file_path,
                content_hash=evidence.content_hash,
                size_bytes=evidence.size_bytes,
                line_count=evidence.line_count,
                start_line=evidence.start_line,
                end_line=evidence.end_line,
            )
            session.add(record)
        else:
            record.content_hash = evidence.content_hash
            record.size_bytes = evidence.size_bytes
            record.line_count = evidence.line_count
            record.start_line = evidence.start_line
            record.end_line = evidence.end_line
        session.commit()
        typer.echo(f"File evidence recorded: {record.id}")
        typer.echo(f"Path: {record.file_path}")
        typer.echo(f"SHA-256: {record.content_hash}")
        typer.echo(f"Size: {record.size_bytes} bytes; lines: {record.line_count}")
        if record.start_line is not None:
            typer.echo(f"Selected line range: {record.start_line}:{record.end_line}")
        typer.echo("File content was not stored or printed.")


@project_app.command("create")
def create_project(name: str):
    """Create a new project."""
    cleaned_name = name.strip()

    if not cleaned_name:
        raise typer.BadParameter("Project name cannot be empty.")

    if len(cleaned_name) > 120:
        raise typer.BadParameter("Project name must be 120 characters or less.")

    initialize_database()
    Session = get_session_factory()

    with Session() as session:
        project = Project(name=cleaned_name)
        session.add(project)

        try:
            session.commit()
            session.refresh(project)
        except IntegrityError:
            session.rollback()
            raise typer.BadParameter(
                f"A project named '{cleaned_name}' already exists."
            )

        typer.echo(f"Project created: {project.name}")
        typer.echo(f"Project ID: {project.id}")


@project_app.command("list")
def list_projects():
    """List existing projects."""
    initialize_database()
    Session = get_session_factory()

    with Session() as session:
        projects = session.scalars(
            select(Project).order_by(Project.created_at)
        ).all()

        if not projects:
            typer.echo("No projects yet. Create one with 'relay project create'.")
            return

        for project in projects:
            typer.echo(f"{project.name}  [{project.id}]")


@project_app.command("status")
def project_status(project: str):
    """Summarize saved sources, conversations, memory review, and repository evidence."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")

        source_rows = session.execute(
            select(ConversationSource.status, func.count())
            .where(ConversationSource.project_id == target.id)
            .group_by(ConversationSource.status)
        ).all()
        source_counts = dict(source_rows)
        source_total = sum(source_counts.values())
        source_summary = ", ".join(
            f"{state}={source_counts[state]}"
            for state in ("pending", "fetched", "parsed", "fetch_failed", "parse_failed")
            if source_counts.get(state)
        ) or "none"

        conversation_count = session.scalar(
            select(func.count(Conversation.id))
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(ConversationSource.project_id == target.id)
        ) or 0
        message_count = session.scalar(
            select(func.count(ConversationMessage.id))
            .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
            .join(ConversationSource, Conversation.source_id == ConversationSource.id)
            .where(ConversationSource.project_id == target.id)
        ) or 0
        memory_rows = session.execute(
            select(ProjectAssertion.status, func.count())
            .where(ProjectAssertion.project_id == target.id)
            .group_by(ProjectAssertion.status)
        ).all()
        memory_counts = dict(memory_rows)
        memory_total = sum(memory_counts.values())
        memory_summary = ", ".join(
            f"{state}={memory_counts[state]}"
            for state in ("proposed", "accepted", "rejected", "superseded")
            if memory_counts.get(state)
        ) or "none"
        repo = session.scalar(
            select(RepositorySnapshot)
            .where(RepositorySnapshot.project_id == target.id)
            .order_by(RepositorySnapshot.inspected_at.desc())
            .limit(1)
        )
        file_evidence_count = session.scalar(
            select(func.count(RepositoryFileEvidence.id)).where(
                RepositoryFileEvidence.project_id == target.id
            )
        ) or 0
        test_result_count = session.scalar(
            select(func.count(RepositoryTestResult.id)).where(
                RepositoryTestResult.project_id == target.id
            )
        ) or 0

        typer.echo(f"Project: {target.name} [{target.id}]")
        typer.echo(f"Sources: {source_total} ({source_summary})")
        typer.echo(f"Conversations: {conversation_count}; messages: {message_count}")
        typer.echo(f"Memory: {memory_total} ({memory_summary})")
        if repo is None:
            typer.echo("Repository: no inspection recorded")
        else:
            tree_state = "dirty" if repo.changed_files else "clean"
            typer.echo(
                f"Repository: {repo.repository_path}; branch={repo.branch or '(detached)'}; "
                f"HEAD={repo.head_commit[:12]}; working_tree={tree_state}; "
                f"file_evidence={file_evidence_count}; test_results={test_result_count}"
            )


@project_app.command("delete")
def delete_project(
    project: str,
    yes: bool = typer.Option(False, "--yes", help="Confirm deletion without a prompt."),
):
    """Delete a project and all sources, transcripts, memory, and repo evidence."""
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        target = _find_project(session, project.strip())
        if target is None:
            raise typer.BadParameter(f"No project named or identified as '{project}'.")
        if not yes:
            typer.confirm(
                f"Delete project '{target.name}' and all its local data?", abort=True
            )
        assertion_ids = session.scalars(
            select(ProjectAssertion.id).where(ProjectAssertion.project_id == target.id)
        ).all()
        if assertion_ids:
            session.execute(delete(AssertionSupersession).where(
                (AssertionSupersession.old_assertion_id.in_(assertion_ids))
                | (AssertionSupersession.replacement_assertion_id.in_(assertion_ids))
            ))
            session.execute(delete(ProjectAssertion).where(
                ProjectAssertion.id.in_(assertion_ids)
            ))
        snapshot_ids = session.scalars(
            select(RepositorySnapshot.id).where(RepositorySnapshot.project_id == target.id)
        ).all()
        if snapshot_ids:
            session.execute(delete(RepositoryTestResult).where(
                RepositoryTestResult.repository_snapshot_id.in_(snapshot_ids)
            ))
            session.execute(delete(RepositoryExcerpt).where(
                RepositoryExcerpt.repository_snapshot_id.in_(snapshot_ids)
            ))
            session.execute(delete(RepositoryFileEvidence).where(
                RepositoryFileEvidence.repository_snapshot_id.in_(snapshot_ids)
            ))
            session.execute(delete(RepositorySnapshot).where(
                RepositorySnapshot.id.in_(snapshot_ids)
            ))
        source_ids = session.scalars(
            select(ConversationSource.id).where(ConversationSource.project_id == target.id)
        ).all()
        for source_id in source_ids:
            source = session.get(ConversationSource, source_id)
            if source is not None:
                _delete_source_data(session, source)
        session.execute(delete(RepositoryFileEvidence).where(
            RepositoryFileEvidence.project_id == target.id
        ))
        session.execute(delete(RepositoryExcerpt).where(
            RepositoryExcerpt.project_id == target.id
        ))
        session.execute(delete(RepositoryTestResult).where(
            RepositoryTestResult.project_id == target.id
        ))
        run_ids = session.scalars(
            select(ExtractionRun.id).where(ExtractionRun.project_id == target.id)
        ).all()
        if run_ids:
            session.execute(delete(ExtractionBatch).where(ExtractionBatch.run_id.in_(run_ids)))
            session.execute(delete(ExtractionRun).where(ExtractionRun.id.in_(run_ids)))
        name = target.name
        session.delete(target)
        session.commit()
    typer.echo(f"Project deleted: {name}")


if __name__ == "__main__":
    app()
