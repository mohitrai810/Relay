"""Import a user-copied transcript from a rendered ChatGPT share page."""

from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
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
_GENERIC_ROLE_LINE = re.compile(
    r"^(User|Assistant|You said|Claude responded):(?:[ \t]*(.*))?$",
    re.IGNORECASE,
)
_COPIED_PAGE_ROLE_LINE = re.compile(
    r"^\s*(User|Assistant|You said|ChatGPT said|Claude responded):(?:[ \t]*(.*))?\s*$",
    re.IGNORECASE,
)
_COPIED_PAGE_CONTROLS = frozenset({"copy", "read aloud", "show more"})
_COPIED_PAGE_DATE = re.compile(
    r"^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}$",
    re.IGNORECASE,
)
_MESSAGE_BLOCK_TAGS = frozenset({"article", "blockquote", "div", "li", "ol", "p", "pre", "table", "ul", "br", "hr"})
_VOID_HTML_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})


class _RenderedShareHTMLParser(HTMLParser):
    """Extract provider message containers from a saved, rendered share page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.messages: list[NormalizedMessage] = []
        self._role: str | None = None
        self._parts: list[str] = []
        self._depth = 0
        self._suppressed = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        marker = attributes.get("data-testid")
        if self._role is None and marker in {"user-message", "assistant-message"}:
            self._role = "user" if marker == "user-message" else "assistant"
            self._parts = []
            self._depth = 1
            self._suppressed = 0
            return
        if self._role is None:
            return
        self._depth += 0 if tag in _VOID_HTML_TAGS else 1
        classes = set((attributes.get("class") or "").split())
        if self._suppressed:
            self._suppressed += 0 if tag in _VOID_HTML_TAGS else 1
        elif "sr-only" in classes:
            self._suppressed = 0 if tag in _VOID_HTML_TAGS else 1
        if self._suppressed == 0 and tag in _MESSAGE_BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._role is None:
            return
        if self._suppressed and tag not in _VOID_HTML_TAGS:
            self._suppressed -= 1
        if tag not in _VOID_HTML_TAGS:
            self._depth -= 1
        if self._suppressed == 0 and tag in _MESSAGE_BLOCK_TAGS:
            self._parts.append("\n")
        if self._depth <= 0:
            content = re.sub(r"\n[ \t]*\n+", "\n\n", "".join(self._parts)).strip()
            if content:
                self.messages.append(NormalizedMessage(
                    role=self._role,
                    content=content,
                    sequence=len(self.messages),
                    metadata={"source_format": "provider_saved_share_html"},
                ))
            self._role = None
            self._parts = []
            self._depth = 0
            self._suppressed = 0

    def handle_data(self, data: str) -> None:
        if self._role is not None and self._suppressed == 0:
            self._parts.append(data)


class ChatGPTTranscriptError(ValueError):
    """A copied transcript is malformed or its source is not supported."""


@dataclass(frozen=True)
class TranscriptImportStats:
    created: int
    updated: int
    unchanged: int
    messages: int


def render_copied_page_transcript(data: bytes, source_url: str) -> tuple[str, int]:
    """Extract provider messages from copied text or a saved rendered HTML page."""
    if len(data) > MAX_TRANSCRIPT_BYTES:
        raise ChatGPTTranscriptError("Transcript exceeds the 10 MiB import limit.")
    match = detect_source_url(source_url.strip())
    if match is None:
        raise ChatGPTTranscriptError(
            "Source URL must be a recognized HTTPS ChatGPT, Claude, or Gemini share link."
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ChatGPTTranscriptError("Copied page text must be UTF-8.") from exc
    is_rendered_html = 'data-testid="user-message"' in text and 'data-testid="assistant-message"' in text
    is_rendered_html = 'data-testid="user-message"' in text and 'data-testid="assistant-message"' in text
    if not is_rendered_html and re.search(r"\bMessage collapsed\b", text, re.IGNORECASE):
        raise ChatGPTTranscriptError(
            "The share page has collapsed messages. Expand them in the browser, copy again, and retry."
        )

    messages: list[NormalizedMessage] = []
    if is_rendered_html:
        parser = _RenderedShareHTMLParser()
        parser.feed(text)
        parser.close()
        messages = parser.messages

    role: str | None = None
    inline_text: str | None = None
    chunks: list[str] = []
    def finish() -> None:
        nonlocal chunks
        content_lines = list(chunks)
        if (
            inline_text
            and len(content_lines) > 1
            and content_lines[0].strip() == inline_text.strip()
        ):
            content_lines.pop(0)
        content = "\n".join(content_lines).strip()
        if role is not None and content:
            messages.append(NormalizedMessage(
                role=role,
                content=content,
                sequence=len(messages),
                metadata={"source_format": "provider_copied_page"},
            ))
        chunks = []

    for raw_line in (() if is_rendered_html else text.splitlines()):
        line = raw_line.strip()
        marker = _COPIED_PAGE_ROLE_LINE.fullmatch(raw_line)
        if marker:
            finish()
            name = marker.group(1).lower()
            role = "user" if name in {"user", "you said"} else "assistant"
            inline_text = (marker.group(2) or "").strip() or None
            if inline_text:
                chunks.append(inline_text)
            continue
        if line.casefold() in _COPIED_PAGE_CONTROLS or _COPIED_PAGE_DATE.fullmatch(line):
            continue
        if role is None:
            # Browser navigation and page chrome may precede the first message.
            continue
        chunks.append(raw_line)
    if not is_rendered_html:
        finish()

    if not messages:
        raise ChatGPTTranscriptError(
            "No conversation role labels found. Copy the rendered share conversation, not terminal output."
        )

    user_label, assistant_label = {
        "claude": ("You said:", "Claude responded:"),
        "chatgpt": ("You said:", "ChatGPT said:"),
    }.get(match.platform, ("User:", "Assistant:"))
    rendered = "\n\n".join(
        f"{user_label if item.role == 'user' else assistant_label}\n{item.content}"
        for item in messages
    ) + "\n"
    if len(rendered.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
        raise ChatGPTTranscriptError("Labeled transcript exceeds the 10 MiB import limit.")
    return rendered, len(messages)


def write_prepared_transcript(data: bytes, source_url: str, output: Path) -> int:
    """Normalize copied provider page text into a new role-labeled local file."""
    rendered, messages = render_copied_page_transcript(data, source_url)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(rendered)
    return messages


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


def parse_labeled_transcript(data: bytes) -> NormalizedConversation:
    """Parse normalized role labels and Claude's visible copied-transcript labels."""
    if len(data) > MAX_TRANSCRIPT_BYTES:
        raise ChatGPTTranscriptError("Transcript exceeds the 10 MiB import limit.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ChatGPTTranscriptError("Transcript must be a UTF-8 text file.") from exc

    messages: list[NormalizedMessage] = []
    role: str | None = None
    chunks: list[str] = []

    def finish() -> None:
        nonlocal chunks
        content = "\n".join(chunks).strip()
        if role is not None and content:
            messages.append(NormalizedMessage(
                role=role, content=content, sequence=len(messages),
                metadata={"source_format": "provider_labeled_copied_transcript"},
            ))
        chunks = []

    for line in text.splitlines():
        match = _GENERIC_ROLE_LINE.fullmatch(line.strip())
        if match:
            finish()
            marker = match.group(1).lower()
            role = "user" if marker in {"user", "you said"} else "assistant"
            if match.group(2):
                chunks.append(match.group(2))
        elif role is not None:
            chunks.append(line)
        elif line.strip():
            raise ChatGPTTranscriptError(
                "Transcript must begin with a User:/Assistant: or Claude 'You said:'/'Claude responded:' role line."
            )
    finish()
    if not messages:
        raise ChatGPTTranscriptError("Transcript contains no non-empty user or assistant messages.")
    return NormalizedConversation(title=None, messages=tuple(messages))


def import_labeled_transcript_data(
    data: bytes, source_url: str, session: Session, project: Project
) -> TranscriptImportStats:
    """Import an explicitly role-labeled copy associated with any recognized share URL."""
    match = detect_source_url(source_url.strip())
    if match is None:
        raise ChatGPTTranscriptError(
            "Source URL must be a recognized HTTPS ChatGPT, Claude, or Gemini share link."
        )
    normalized = parse_labeled_transcript(data)
    return _persist_transcript(
        normalized, source_url.strip(), match.platform, session, project,
        parser_version="provider-copied-transcript-v2",
    )


def import_labeled_transcript(
    path: Path, source_url: str, session: Session, project: Project
) -> TranscriptImportStats:
    if not path.is_file():
        raise ChatGPTTranscriptError("Transcript path must point to a local file.")
    try:
        if path.stat().st_size > MAX_TRANSCRIPT_BYTES:
            raise ChatGPTTranscriptError("Transcript exceeds the 10 MiB import limit.")
        data = path.read_bytes()
    except OSError as exc:
        raise ChatGPTTranscriptError(f"Could not read transcript file: {exc}") from exc
    return import_labeled_transcript_data(data, source_url, session, project)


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
    return _persist_transcript(
        normalized, source_url.strip(), "chatgpt", session, project,
        parser_version=PARSER_VERSION,
    )


def _persist_transcript(
    normalized: NormalizedConversation, cleaned_url: str, platform: str,
    session: Session, project: Project, parser_version: str,
) -> TranscriptImportStats:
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
    source = session.scalar(
        select(ConversationSource).where(
            ConversationSource.project_id == project.id,
            ConversationSource.source_url == cleaned_url,
        )
    )
    if source is None:
        source = ConversationSource(
            project_id=project.id,
            platform=platform,
            source_url=cleaned_url,
        )
        session.add(source)
        session.flush()

    existing_conversation = session.scalar(
        select(Conversation).where(Conversation.source_id == source.id)
    )
    _conversation, changed = persist_normalized_conversation(
        session, source, normalized, content_hash, parser_version=parser_version
    )
    if not changed:
        return TranscriptImportStats(0, 0, 1, 0)
    return TranscriptImportStats(
        created=int(existing_conversation is None),
        updated=int(existing_conversation is not None),
        unchanged=0,
        messages=len(normalized.messages),
    )
