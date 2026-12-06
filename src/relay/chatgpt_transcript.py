"""Import a user-copied transcript from a rendered ChatGPT share page."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.models import Conversation, ConversationSource, Project
from relay.normalization import NormalizedConversation, NormalizedMessage, persist_normalized_conversation
from relay.sources import detect_source_url


MAX_TRANSCRIPT_BYTES = 10 * 1024 * 1024
PARSER_VERSION = "chatgpt-copied-transcript-v1"
_ROLE_LINE = re.compile(r"^(You said:|ChatGPT said:)\s*$")


class ChatGPTTranscriptError(ValueError):
    """A copied transcript is malformed or its source is not supported."""


@dataclass(frozen=True)
class TranscriptImportStats:
    created: int
    updated: int
    unchanged: int
    messages: int


def parse_chatgpt_transcript(data: bytes) -> NormalizedConversation:
    """Parse plain text copied from a ChatGPT conversation's rendered UI.

    Supported role separators are the visible labels ``You said:`` and
    ``ChatGPT said:`` on their own lines. Message bodies, including code and
    blank lines, are retained as text. Provider IDs and timestamps are not
    present in this format and are therefore not inferred.
    """
    if len(data) > MAX_TRANSCRIPT_BYTES:
        raise ChatGPTTranscriptError("Transcript exceeds the 10 MiB import limit.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ChatGPTTranscriptError("Transcript must be a UTF-8 text file.") from exc

    messages: list[NormalizedMessage] = []
    current_role: str | None = None
    chunks: list[str] = []

    def finish_message() -> None:
        nonlocal chunks
        if current_role is None:
            return
        content = "\n".join(chunks).strip()
        if content:
            messages.append(
                NormalizedMessage(
                    role=current_role,
                    content=content,
                    sequence=len(messages),
                    metadata={"source_format": "chatgpt_copied_transcript"},
                )
            )
        chunks = []

    for line in text.splitlines():
        match = _ROLE_LINE.fullmatch(line.strip())
        if match:
            finish_message()
            current_role = "user" if match.group(1) == "You said:" else "assistant"
        elif current_role is not None:
            chunks.append(line)
        elif line.strip():
            raise ChatGPTTranscriptError(
                "Transcript must begin with a 'You said:' or 'ChatGPT said:' role line."
            )
    finish_message()
    if not messages:
        raise ChatGPTTranscriptError("Transcript contains no non-empty user or assistant messages.")
    return NormalizedConversation(title=None, messages=tuple(messages))


def import_chatgpt_transcript(
    path: Path, source_url: str, session: Session, project: Project
) -> TranscriptImportStats:
    """Import copied transcript text, linked to its explicitly supplied share URL."""
    match = detect_source_url(source_url.strip())
    if match is None or match.platform != "chatgpt":
        raise ChatGPTTranscriptError("Source URL must be a recognized HTTPS ChatGPT share link.")
    try:
        if not path.is_file():
            raise ChatGPTTranscriptError("Transcript path must point to a local file.")
        if path.stat().st_size > MAX_TRANSCRIPT_BYTES:
            raise ChatGPTTranscriptError("Transcript exceeds the 10 MiB import limit.")
        data = path.read_bytes()
    except OSError as exc:
        raise ChatGPTTranscriptError(f"Could not read transcript file: {exc}") from exc

    return import_chatgpt_transcript_data(data, source_url, session, project)


def import_chatgpt_transcript_data(
    data: bytes, source_url: str, session: Session, project: Project
) -> TranscriptImportStats:
    """Import bounded transcript bytes, such as text read from standard input."""
    match = detect_source_url(source_url.strip())
    if match is None or match.platform != "chatgpt":
        raise ChatGPTTranscriptError("Source URL must be a recognized HTTPS ChatGPT share link.")
    normalized = parse_chatgpt_transcript(data)
    digest_payload = {
        "title": normalized.title,
        "messages": [
            {"role": item.role, "content": item.content, "sequence": item.sequence}
            for item in normalized.messages
        ],
    }
    content_hash = hashlib.sha256(
        json.dumps(digest_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    cleaned_url = source_url.strip()
    source = session.scalar(
        select(ConversationSource).where(
            ConversationSource.project_id == project.id,
            ConversationSource.source_url == cleaned_url,
        )
    )
    if source is None:
        source = ConversationSource(
            project_id=project.id,
            platform="chatgpt",
            source_url=cleaned_url,
        )
        session.add(source)
        session.flush()

    existing_conversation = session.scalar(
        select(Conversation).where(Conversation.source_id == source.id)
    )
    _conversation, changed = persist_normalized_conversation(
        session, source, normalized, content_hash, parser_version=PARSER_VERSION
    )
    if not changed:
        return TranscriptImportStats(0, 0, 1, 0)
    return TranscriptImportStats(
        created=int(existing_conversation is None),
        updated=int(existing_conversation is not None),
        unchanged=0,
        messages=len(normalized.messages),
    )
