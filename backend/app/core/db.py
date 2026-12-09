from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine():
    # hide_parameters keeps bound values (possible PHI) out of error text.
    return create_engine(
        get_settings().resolved_database_url(),
        pool_pre_ping=True,
        hide_parameters=True,
    )


@lru_cache
def get_owner_engine():
    return create_engine(
        get_settings().resolved_owner_database_url(),
        pool_pre_ping=True,
        hide_parameters=True,
    )


@lru_cache
def _session_factory():
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def SessionLocal() -> Session:
    return _session_factory()()


@contextmanager
def session_scope():
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_engine_cache() -> None:
    for fn in (get_engine, get_owner_engine, _session_factory):
        fn.cache_clear()
