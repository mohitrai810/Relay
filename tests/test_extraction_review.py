import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from relay.database import Base
from relay.extraction_eval import build_extraction_fixture, write_extraction_fixture
from relay.models import Conversation, ConversationMessage, ConversationSource, Project


def _project_with_messages(session):
    project = Project(name="Private evaluation")
    session.add(project)
    session.flush()
    source = ConversationSource(
        project_id=project.id,
        platform="claude",
        source_url="https://claude.ai/share/private-fixture-source",
    )
    session.add(source)
    session.flush()
    conversation = Conversation(source_id=source.id, content_hash="a" * 64)
    session.add(conversation)
    session.flush()
    session.add_all(
        [
            ConversationMessage(
                conversation_id=conversation.id,
                role="user",
                content="Never disable certificate verification.",
                sequence=0,
            ),
            ConversationMessage(
                conversation_id=conversation.id,
                role="assistant",
                content="We decided to retain the strict TLS client.",
                sequence=1,
            ),
        ]
    )
    session.flush()
    return project, conversation.id


def test_private_evaluation_fixture_defaults_to_user_messages_and_omits_source_url():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            project, conversation_id = _project_with_messages(session)
            fixture = build_extraction_fixture(session, project)

        assert fixture["include_assistant"] is False
        assert len(fixture["items"]) == 1
        assert fixture["items"][0]["role"] == "user"
        assert fixture["items"][0]["conversation_id"] == conversation_id
        assert fixture["items"][0]["expected"] == []
        assert "claude.ai" not in json.dumps(fixture)
    finally:
        engine.dispose()


def test_private_evaluation_fixture_can_include_assistant_messages():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            project, _ = _project_with_messages(session)
            fixture = build_extraction_fixture(
                session, project, include_assistant=True
            )
        assert fixture["include_assistant"] is True
        assert [item["role"] for item in fixture["items"]] == ["user", "assistant"]
    finally:
        engine.dispose()


def test_fixture_writer_refuses_to_overwrite_existing_private_labels(tmp_path):
    output = tmp_path / "fixture.json"
    output.write_text("manually labeled data", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_extraction_fixture({"items": []}, output)
    assert output.read_text(encoding="utf-8") == "manually labeled data"


def test_empty_project_cannot_create_an_empty_evaluation_fixture():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            project = Project(name="Empty")
            session.add(project)
            session.flush()
            with pytest.raises(ValueError, match="no eligible imported messages"):
                build_extraction_fixture(session, project)
    finally:
        engine.dispose()
