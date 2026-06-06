"""SQLite engine + session factory.

SQLite is intentional (see docs/CHOICES.md): a single-file, zero-admin store is
the right default for a take-home and keeps "5 commands to run" honest. The ORM
layer is plain SQLAlchemy so swapping to Postgres is a URL change.
"""
from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

ROOT = Path(__file__).resolve().parent.parent
DB_URL = os.environ.get("STORE_DB_URL", f"sqlite:///{ROOT / 'store_intelligence.db'}")

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {},
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
