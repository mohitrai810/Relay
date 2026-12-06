from sqlalchemy import create_engine, inspect, text

from relay.database import (
    _ensure_assertion_state_columns,
    _ensure_repository_evidence_line_columns,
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
