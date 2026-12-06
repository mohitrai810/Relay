
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from relay.config import get_database_path


class Base(DeclarativeBase):
    pass


def get_engine():
    database_path = get_database_path()

    return create_engine(
        f"sqlite:///{database_path.as_posix()}",
        echo=False,
    )


def get_session_factory():
    engine = get_engine()

    return sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )


def initialize_database():
    # Import models so SQLAlchemy registers their tables.
    from relay import models  # noqa: F401

    engine = get_engine()
    Base.metadata.create_all(engine)
    _ensure_assertion_state_columns(engine)
    _ensure_repository_evidence_line_columns(engine)
    _ensure_conversation_parser_version_column(engine)
    _ensure_source_diagnostic_columns(engine)
    engine.dispose()


def _ensure_assertion_state_columns(engine):
    """Add the state dimensions to databases created by earlier Relay builds."""
    columns = {column["name"] for column in inspect(engine).get_columns("project_assertions")}
    additions = {
        "implementation_state": "VARCHAR(24) NOT NULL DEFAULT 'unknown'",
        "validation_state": "VARCHAR(24) NOT NULL DEFAULT 'not_run'",
        "implementation_ref": "VARCHAR(2048)",
        "validation_ref": "VARCHAR(2048)",
    }
    with engine.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(
                    text(f"ALTER TABLE project_assertions ADD COLUMN {name} {definition}")
                )


def _ensure_repository_evidence_line_columns(engine):
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("repository_file_evidence")
    }
    additions = {"start_line": "INTEGER", "end_line": "INTEGER"}
    with engine.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(
                    text(f"ALTER TABLE repository_file_evidence ADD COLUMN {name} {definition}")
                )


def _ensure_conversation_parser_version_column(engine):
    """Track which parser produced provider-imported normalized records."""
    columns = {column["name"] for column in inspect(engine).get_columns("conversations")}
    if "parser_version" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE conversations ADD COLUMN parser_version VARCHAR(64)")
            )


def _ensure_source_diagnostic_columns(engine):
    """Add nullable source check diagnostics to databases created by older builds."""
    columns = {column["name"] for column in inspect(engine).get_columns("conversation_sources")}
    additions = {
        "last_checked_at": "DATETIME",
        "last_error": "TEXT",
    }
    with engine.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.execute(
                    text(f"ALTER TABLE conversation_sources ADD COLUMN {name} {definition}")
                )
