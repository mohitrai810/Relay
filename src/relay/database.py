
from sqlalchemy import create_engine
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
    engine.dispose()
