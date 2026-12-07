"""Timestamp provenance helpers for memory currentness."""

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.models import Conversation, ConversationMessage, ProjectAssertion


@dataclass(frozen=True)
class EvidenceTiming:
    """Source event time and Relay import time, kept deliberately distinct."""

    message_at: datetime | None
    imported_at: datetime | None


def evidence_timing(session: Session, item: ProjectAssertion) -> EvidenceTiming:
    if not item.evidence_message_id:
        return EvidenceTiming(message_at=None, imported_at=None)
    row = session.execute(
        select(ConversationMessage.created_at, Conversation.imported_at)
        .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
        .where(ConversationMessage.id == item.evidence_message_id)
    ).first()
    if row is None:
        return EvidenceTiming(message_at=None, imported_at=None)
    return EvidenceTiming(message_at=row[0], imported_at=row[1])


def timestamp_label(value: datetime | None) -> str:
    """Format stored UTC timestamps consistently despite SQLite dropping tzinfo."""
    if value is None:
        return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

