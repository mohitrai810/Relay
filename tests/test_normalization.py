import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from relay.database import Base
from relay.models import Conversation, ConversationMessage, ConversationSource, ExtractionScan, Project
from relay.normalization import (
    NormalizedConversation,
    NormalizedMessage,
    persist_normalized_conversation,
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        project = Project(name="Test project")
        session.add(project)
        session.flush()
        source = ConversationSource(
            project_id=project.id,
            platform="chatgpt",
            source_url="https://chatgpt.com/share/example",
        )
        session.add(source)
        session.flush()
        yield session, source
        session.rollback()
    engine.dispose()


def make_conversation(reply="Hello"):
    return NormalizedConversation(
        title="Example conversation",
        messages=(
            NormalizedMessage(
                role="user",
                content="Hi",
                sequence=0,
                provider_message_id="m1",
                metadata={"branch": "main"},
            ),
            NormalizedMessage(
                role="assistant",
                content=reply,
                sequence=1,
                provider_message_id="m2",
                parent_provider_message_id="m1",
            ),
        ),
    )


def test_persist_normalized_conversation_keeps_order_and_provenance(db_session):
    session, source = db_session
    conversation, changed = persist_normalized_conversation(
        session, source, make_conversation(), "a" * 64
    )
    session.commit()

    assert changed is True
    assert source.status == "parsed"
    assert conversation.title == "Example conversation"
    messages = session.scalars(
        select(ConversationMessage)
        .where(ConversationMessage.conversation_id == conversation.id)
        .order_by(ConversationMessage.sequence)
    ).all()
    assert [(message.role, message.content) for message in messages] == [
        ("user", "Hi"),
        ("assistant", "Hello"),
    ]
    assert messages[0].metadata_json == {"branch": "main"}
    assert messages[1].parent_provider_message_id == "m1"


def test_same_hash_is_idempotent(db_session):
    session, source = db_session
    first, changed = persist_normalized_conversation(
        session, source, make_conversation(), "b" * 64
    )
    session.commit()
    second, changed_again = persist_normalized_conversation(
        session, source, make_conversation("A changed page that should be ignored"), "b" * 64
    )
    session.commit()

    assert changed is True
    assert changed_again is False
    assert first.id == second.id
    assert session.scalar(select(func.count()).select_from(Conversation)) == 1
    assert session.scalar(select(func.count()).select_from(ConversationMessage)) == 2


def test_parser_version_change_reprocesses_same_source_hash(db_session):
    session, source = db_session
    first, changed = persist_normalized_conversation(
        session, source, make_conversation("Parser one"), "a" * 64,
        parser_version="chatgpt-share-html-v1",
    )
    assert changed is True
    session.flush()

    same, changed = persist_normalized_conversation(
        session, source, make_conversation("Parser two"), "a" * 64,
        parser_version="chatgpt-share-html-v2",
    )

    assert changed is True
    assert same.id == first.id
    assert same.parser_version == "chatgpt-share-html-v2"
    message = session.scalar(select(ConversationMessage).where(
        ConversationMessage.conversation_id == same.id,
        ConversationMessage.sequence == 1,
    ))
    assert message.content == "Parser two"


def test_changed_hash_replaces_messages_without_duplicating_conversation(db_session):
    session, source = db_session
    first, _ = persist_normalized_conversation(
        session, source, make_conversation(), "c" * 64
    )
    session.commit()
    updated, changed = persist_normalized_conversation(
        session, source, make_conversation("Updated reply"), "d" * 64
    )
    session.commit()

    assert changed is True
    assert updated.id == first.id
    assert session.scalar(select(func.count()).select_from(Conversation)) == 1
    messages = session.scalars(
        select(ConversationMessage).order_by(ConversationMessage.sequence)
    ).all()
    assert len(messages) == 2
    assert messages[-1].content == "Updated reply"


def test_changed_conversation_clears_obsolete_extraction_scan_records(db_session):
    session, source = db_session
    conversation, _ = persist_normalized_conversation(
        session, source, make_conversation(), "e" * 64
    )
    old_message = session.scalar(
        select(ConversationMessage).where(ConversationMessage.conversation_id == conversation.id)
    )
    session.add(ExtractionScan(message_id=old_message.id, ruleset_version="heuristic-v1"))
    session.commit()

    persist_normalized_conversation(session, source, make_conversation("Updated reply"), "f" * 64)
    session.commit()

    assert session.scalar(select(func.count()).select_from(ExtractionScan)) == 0


def test_normalized_conversation_rejects_invalid_sequence_and_role():
    with pytest.raises(ValueError, match="sequence"):
        NormalizedConversation(
            title=None,
            messages=(
                NormalizedMessage(role="user", content="a", sequence=0),
                NormalizedMessage(role="assistant", content="b", sequence=0),
            ),
        )
    with pytest.raises(ValueError, match="role"):
        NormalizedConversation(
            title=None,
            messages=(NormalizedMessage(role="developer", content="x", sequence=0),),
        )
