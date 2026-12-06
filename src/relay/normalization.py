"""Provider-neutral conversation values and persistence operations."""

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from relay.models import Conversation, ConversationMessage, ConversationSource, ExtractionScan


ALLOWED_ROLES = frozenset({"system", "user", "assistant", "tool"})


@dataclass(frozen=True)
class NormalizedMessage:
    role: str
    content: str
    sequence: int
    provider_message_id: str | None = None
    parent_provider_message_id: str | None = None
    created_at: datetime | None = None
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class NormalizedConversation:
    title: str | None
    messages: tuple[NormalizedMessage, ...]

    def __post_init__(self):
        if not self.messages:
            raise ValueError("A normalized conversation must contain at least one message.")
        sequences = set()
        for message in self.messages:
            if message.role not in ALLOWED_ROLES:
                raise ValueError(f"Unsupported normalized message role: {message.role!r}.")
            if not isinstance(message.content, str):
                raise ValueError("Message content must be text.")
            if message.sequence < 0 or message.sequence in sequences:
                raise ValueError("Message sequence values must be unique and non-negative.")
            if not isinstance(message.metadata, dict):
                raise ValueError("Message metadata must be a dictionary.")
            sequences.add(message.sequence)


def persist_normalized_conversation(
    session: Session,
    source: ConversationSource,
    normalized: NormalizedConversation,
    content_hash: str,
    parser_version: str | None = None,
) -> tuple[Conversation, bool]:
    """Persist a normalized snapshot, replacing old messages only on change.

    The caller owns the transaction and should commit after this function
    returns. A repeated source hash is a no-op and creates no duplicate rows.
    """
    if len(content_hash) != 64 or any(ch not in "0123456789abcdef" for ch in content_hash):
        raise ValueError("content_hash must be a lowercase SHA-256 hex digest.")

    conversation = session.scalar(
        select(Conversation).where(Conversation.source_id == source.id)
    )
    if (
        conversation is not None
        and conversation.content_hash == content_hash
        and (parser_version is None or conversation.parser_version == parser_version)
    ):
        source.status = "parsed"
        return conversation, False

    is_new = conversation is None
    if is_new:
        conversation = Conversation(source_id=source.id, content_hash=content_hash)
        session.add(conversation)
        session.flush()
    else:
        previous_message_ids = select(ConversationMessage.id).where(
            ConversationMessage.conversation_id == conversation.id
        )
        session.execute(
            delete(ExtractionScan).where(ExtractionScan.message_id.in_(previous_message_ids))
        )
        session.execute(
            delete(ConversationMessage).where(
                ConversationMessage.conversation_id == conversation.id
            )
        )

    conversation.title = normalized.title
    conversation.content_hash = content_hash
    if parser_version is not None:
        conversation.parser_version = parser_version
    conversation.imported_at = datetime.now(timezone.utc)
    for item in sorted(normalized.messages, key=lambda message: message.sequence):
        session.add(
            ConversationMessage(
                conversation_id=conversation.id,
                provider_message_id=item.provider_message_id,
                parent_provider_message_id=item.parent_provider_message_id,
                role=item.role,
                content=item.content,
                sequence=item.sequence,
                created_at=item.created_at,
                metadata_json=item.metadata,
            )
        )
    source.status = "parsed"
    session.flush()
    return conversation, True
