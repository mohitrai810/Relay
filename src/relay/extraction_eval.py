"""Prepare local, manually labeled evaluation fixtures from a Relay project."""

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay.models import Conversation, ConversationMessage, ConversationSource, Project


MAX_FIXTURE_BYTES = 10 * 1024 * 1024


def build_extraction_fixture(
    session: Session, project: Project, *, include_assistant: bool = False
) -> dict:
    """Copy eligible local messages into a blank labeling fixture without source URLs."""
    roles = ("user", "assistant") if include_assistant else ("user",)
    messages = session.scalars(
        select(ConversationMessage)
        .join(Conversation, ConversationMessage.conversation_id == Conversation.id)
        .join(ConversationSource, Conversation.source_id == ConversationSource.id)
        .where(
            ConversationSource.project_id == project.id,
            ConversationMessage.role.in_(roles),
        )
        .order_by(
            Conversation.imported_at,
            Conversation.id,
            ConversationMessage.sequence,
        )
    ).all()
    items = [
        {
            "conversation_id": message.conversation_id,
            "message_id": message.id,
            "role": message.role,
            "content": message.content,
            "expected": [],
        }
        for message in messages
    ]
    if not items:
        raise ValueError("Selected project has no eligible imported messages to label.")
    payload = {
        "description": (
            "Private project extraction fixture. Label expected items, keep this file local, "
            "and do not commit conversation text. Each expected entry is an exact kind/content pair."
        ),
        "include_assistant": include_assistant,
        "items": items,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if len(encoded) > MAX_FIXTURE_BYTES:
        raise ValueError(
            "Evaluation fixture exceeds the 10 MiB limit; select a smaller project or sample."
        )
    return payload


def write_extraction_fixture(payload: dict, output: Path) -> int:
    """Create a new UTF-8 fixture file without overwriting an existing path."""
    output.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(encoded)
        handle.write("\n")
    return len(encoded.encode("utf-8"))
