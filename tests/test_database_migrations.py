from sqlalchemy import create_engine, inspect, text

from relay.database import (
    _ensure_assertion_state_columns,
    _ensure_repository_evidence_line_columns,
    _ensure_conversation_parser_version_column,
    _ensure_source_diagnostic_columns,
)


def test_existing_assertions_get_independent_state_columns():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE project_assertions (id VARCHAR(36) PRIMARY KEY)"))
        connection.execute(text("INSERT INTO project_assertions (id) VALUES ('old-item')"))

    _ensure_assertion_state_columns(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("project_assertions")}
    assert {
        "implementation_state", "validation_state", "implementation_ref", "validation_ref"
    } <= columns
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT implementation_state, validation_state "
                "FROM project_assertions WHERE id='old-item'"
            )
        ).one()
    assert row == ("unknown", "not_run")
    engine.dispose()


def test_existing_repository_evidence_gets_optional_line_range_columns():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE repository_file_evidence (id VARCHAR(36) PRIMARY KEY)"))

    _ensure_repository_evidence_line_columns(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("repository_file_evidence")}
    assert {"start_line", "end_line"} <= columns
    engine.dispose()


def test_existing_conversations_get_optional_parser_version_column():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE conversations (id VARCHAR(36) PRIMARY KEY, content_hash VARCHAR(64))"
        ))
        connection.execute(text(
            "INSERT INTO conversations (id, content_hash) VALUES ('old-chat', 'abc')"
        ))

    _ensure_conversation_parser_version_column(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("conversations")}
    assert "parser_version" in columns
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT parser_version FROM conversations WHERE id='old-chat'"
        )).scalar_one() is None
    engine.dispose()


def test_existing_sources_get_optional_fetch_diagnostic_columns():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE conversation_sources (id VARCHAR(36) PRIMARY KEY)"
        ))
        connection.execute(text(
            "INSERT INTO conversation_sources (id) VALUES ('old-source')"
        ))

    _ensure_source_diagnostic_columns(engine)

    columns = {column["name"] for column in inspect(engine).get_columns("conversation_sources")}
    assert {"last_checked_at", "last_error"} <= columns
    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT last_checked_at, last_error FROM conversation_sources WHERE id='old-source'"
        )).one()
    assert row == (None, None)
    engine.dispose()
