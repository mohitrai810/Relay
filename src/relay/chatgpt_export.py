"""Offline importer for a user-provided ChatGPT conversations.json export."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.models import Conversation, ConversationSource, Project
from relay.normalization import NormalizedConversation, NormalizedMessage, persist_normalized_conversation


PARSER_VERSION = "chatgpt-export-json-v1"
MAX_EXPORT_BYTES = 100 * 1024 * 1024
MAX_CONVERSATIONS = 5000
MAX_MESSAGES_PER_CONVERSATION = 25_000


class ChatGPTExportError(ValueError):
    """The selected file is not a supported, well-formed ChatGPT export."""


@dataclass(frozen=True)
class ParsedExportConversation:
    provider_id: str
    title: str | None
    normalized: NormalizedConversation
    content_hash: str


@dataclass(frozen=True)
class ExportImportStats:
    created: int
    updated: int
    unchanged: int
    messages: int
    skipped: int = 0


def _message_text(content: object) -> tuple[str, int]:
    if not isinstance(content, dict):
        return "", 0
    parts = content.get("parts")
    if not isinstance(parts, list):
        return "", 0
    text_parts: list[str] = []
    omitted = 0
    for part in parts:
        if isinstance(part, str):
            if part.strip():
                text_parts.append(part)
        elif isinstance(part, dict):
            text_value = part.get("text")
            if isinstance(text_value, str) and text_value.strip():
                text_parts.append(text_value)
            else:
                omitted += 1
        else:
            omitted += 1
    return "\n".join(text_parts).strip(), omitted


def _created_at(value: object) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _conversation_path(conversation: dict, mapping: dict) -> list[tuple[str, dict]]:
    current = conversation.get("current_node")
    if not isinstance(current, str) or current not in mapping:
        leaves = []
        for node_id, node in mapping.items():
            children = node.get("children") if isinstance(node, dict) else None
            if isinstance(node, dict) and not children:
                leaves.append(node_id)
        if len(leaves) != 1:
            raise ChatGPTExportError(
                "Conversation has multiple or missing branch tips; an explicit current_node is required."
            )
        current = leaves[0]

    reverse_path: list[tuple[str, dict]] = []
    visited: set[str] = set()
    while current is not None:
        if current in visited:
            raise ChatGPTExportError("Conversation branch contains a parent cycle.")
        visited.add(current)
        node = mapping.get(current)
        if not isinstance(node, dict):
            raise ChatGPTExportError("Conversation branch points to a missing node.")
        reverse_path.append((current, node))
        parent = node.get("parent")
        current = parent if isinstance(parent, str) else None
        if len(reverse_path) > MAX_MESSAGES_PER_CONVERSATION:
            raise ChatGPTExportError("Conversation exceeds the 25,000 message limit.")
    return list(reversed(reverse_path))


def _parse_conversation(raw: object) -> ParsedExportConversation | None:
    if not isinstance(raw, dict):
        raise ChatGPTExportError("Each exported conversation must be an object.")
    provider_id = raw.get("id")
    mapping = raw.get("mapping")
    if not isinstance(provider_id, str) or not provider_id.strip():
        raise ChatGPTExportError("Exported conversation is missing its provider ID.")
    if len(provider_id) > 500:
        raise ChatGPTExportError("Exported conversation provider ID is too long.")
    if not isinstance(mapping, dict):
        raise ChatGPTExportError(f"Conversation {provider_id!r} has no message mapping.")

    messages: list[NormalizedMessage] = []
    for _node_id, node in _conversation_path(raw, mapping):
        raw_message = node.get("message")
        if not isinstance(raw_message, dict):
            continue
        author = raw_message.get("author")
        role = author.get("role") if isinstance(author, dict) else None
        if role == "developer":
            role = "system"
        if role not in {"user", "assistant", "system", "tool"}:
            continue

        content, omitted_parts = _message_text(raw_message.get("content"))
        if omitted_parts:
            marker = f"[{omitted_parts} non-text attachment(s) omitted]"
            content = f"{content}\n{marker}" if content else marker
        if not content:
            continue

        provider_message_id = raw_message.get("id")
        if not isinstance(provider_message_id, str) or not provider_message_id:
            provider_message_id = _node_id
        parent_message_id = node.get("parent")
        parent_node = mapping.get(parent_message_id) if isinstance(parent_message_id, str) else None
        parent_message = parent_node.get("message") if isinstance(parent_node, dict) else None
        if isinstance(parent_message, dict) and isinstance(parent_message.get("id"), str):
            parent_message_id = parent_message["id"]
        elif not isinstance(parent_message_id, str):
            parent_message_id = None

        messages.append(
            NormalizedMessage(
                role=role,
                content=content,
                sequence=len(messages),
                provider_message_id=provider_message_id,
                parent_provider_message_id=parent_message_id,
                created_at=_created_at(raw_message.get("create_time")),
                metadata={
                    "source_format": "chatgpt_export_json",
                    "branch_selection": "current_node_path",
                    "omitted_nontext_parts": omitted_parts,
                },
            )
        )

    if not messages:
        return None

    title = raw.get("title")
    title = title.strip()[:500] if isinstance(title, str) and title.strip() else None
    normalized = NormalizedConversation(title=title, messages=tuple(messages))
    digest_input = {
        "title": normalized.title,
        "messages": [
            {
                "role": item.role,
                "content": item.content,
                "sequence": item.sequence,
                "provider_message_id": item.provider_message_id,
                "parent_provider_message_id": item.parent_provider_message_id,
                "created_at": item.created_at.isoformat() if item.created_at else None,
                "metadata": item.metadata,
            }
            for item in normalized.messages
        ],
    }
    content_hash = hashlib.sha256(
        json.dumps(digest_input, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return ParsedExportConversation(provider_id, title, normalized, content_hash)


def _parse_export_data(
    data: bytes,
) -> tuple[tuple[ParsedExportConversation, ...], int]:
    """Parse conversations and count entries with no supported text messages."""
    if len(data) > MAX_EXPORT_BYTES:
        raise ChatGPTExportError("Export exceeds the 100 MiB import limit.")
    try:
        payload = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ChatGPTExportError("File is not valid UTF-8 ChatGPT export JSON.") from exc

    conversations = payload.get("conversations") if isinstance(payload, dict) else payload
    if not isinstance(conversations, list):
        raise ChatGPTExportError("Expected a conversations.json array or an object with a conversations array.")
    if len(conversations) > MAX_CONVERSATIONS:
        raise ChatGPTExportError("Export exceeds the 5,000 conversation limit.")
    parsed_items = tuple(_parse_conversation(item) for item in conversations)
    parsed = tuple(item for item in parsed_items if item is not None)
    if not parsed_items:
        raise ChatGPTExportError("Export contains no conversations.")
    return parsed, len(parsed_items) - len(parsed)


def parse_chatgpt_export(data: bytes) -> tuple[ParsedExportConversation, ...]:
    """Parse ChatGPT export JSON, selecting each conversation's current branch."""
    parsed, _skipped = _parse_export_data(data)
    if not parsed:
        raise ChatGPTExportError("Export contains no conversations with supported text messages.")
    return parsed


def _persist_parsed_export(
    parsed_conversations: tuple[ParsedExportConversation, ...],
    session: Session,
    project: Project,
    *,
    skipped: int = 0,
) -> ExportImportStats:
    created = updated = unchanged = imported_messages = 0
    for parsed in parsed_conversations:
        source_url = f"chatgpt-export://conversation/{quote(parsed.provider_id, safe='')}"
        source = session.scalar(
            select(ConversationSource).where(
                ConversationSource.project_id == project.id,
                ConversationSource.source_url == source_url,
            )
        )
        if source is None:
            source = ConversationSource(
                project_id=project.id,
                platform="chatgpt",
                source_url=source_url,
            )
            session.add(source)
            session.flush()
            was_created = True
        else:
            was_created = False

        existing = session.scalar(
            select(Conversation).where(Conversation.source_id == source.id)
        )
        _conversation, changed = persist_normalized_conversation(
            session, source, parsed.normalized, parsed.content_hash,
            parser_version=PARSER_VERSION,
        )
        if changed:
            imported_messages += len(parsed.normalized.messages)
            if was_created or existing is None:
                created += 1
            else:
                updated += 1
        else:
            unchanged += 1

    return ExportImportStats(created, updated, unchanged, imported_messages, skipped)


def import_chatgpt_export(
    path: Path, session: Session, project: Project
) -> ExportImportStats:
    """Import one JSON file or extracted ChatGPT export folder, fully offline."""
    skipped = 0
    try:
        if path.is_dir():
            root = path.resolve(strict=True)
            files = sorted(path.glob("conversations*.json"))
            if not files:
                raise ChatGPTExportError(
                    "Export folder has no conversations*.json files. Select the extracted ChatGPT export folder."
                )
            total_bytes = 0
            parsed: list[ParsedExportConversation] = []
            skipped = 0
            for shard in files:
                resolved = shard.resolve(strict=True)
                if resolved.parent != root or not resolved.is_file():
                    raise ChatGPTExportError(
                        "Export conversation shards must be regular files directly inside the selected folder."
                    )
                size = resolved.stat().st_size
                total_bytes += size
                if total_bytes > MAX_EXPORT_BYTES:
                    raise ChatGPTExportError("Export exceeds the 100 MiB import limit.")
                shard_conversations, shard_skipped = _parse_export_data(resolved.read_bytes())
                parsed.extend(shard_conversations)
                skipped += shard_skipped
                if len(parsed) > MAX_CONVERSATIONS:
                    raise ChatGPTExportError("Export exceeds the 5,000 conversation limit.")
            parsed_conversations = tuple(parsed)
        else:
            if not path.is_file():
                raise ChatGPTExportError("Export path must point to a local JSON file or export folder.")
            if path.stat().st_size > MAX_EXPORT_BYTES:
                raise ChatGPTExportError("Export exceeds the 100 MiB import limit.")
            parsed_conversations, skipped = _parse_export_data(path.read_bytes())
        if not parsed_conversations:
            raise ChatGPTExportError(
                "Export contains no conversations with supported text messages."
            )
    except ChatGPTExportError:
        raise
    except OSError as exc:
        raise ChatGPTExportError(f"Could not read export file or folder: {exc}") from exc

    return _persist_parsed_export(
        parsed_conversations, session, project, skipped=skipped
    )
