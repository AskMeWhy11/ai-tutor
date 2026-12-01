"""PostgreSQL storage for global and per-case prompt documents."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url

PromptDocument = dict[str, Any]
_WRITE_LOCK = 624869317  # Transaction lock shared by editor and importer.


def database_engine(database_url: str) -> Engine:
    if not database_url:
        raise ValueError("Для PostgreSQL укажите DATABASE_URL")
    url = make_url(database_url)
    if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL должен указывать на PostgreSQL")
    return create_engine(
        url.set(drivername="postgresql+psycopg"),
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 5},
    )


class PromptTransaction:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def read(self) -> PromptDocument | None:
        rows = self._connection.execute(
            text("SELECT scope, scope_key, payload FROM prompt_documents")
        )
        document: PromptDocument | None = None
        cases: PromptDocument = {}
        for scope, key, payload in rows:
            if scope == "global":
                document = payload
            else:
                cases[key] = payload
        if document is None:
            if cases:
                raise RuntimeError("В БД есть промпты кейсов без глобального документа")
            return None
        if cases or "cases" in document:
            document["cases"] = cases
        return document

    def write(self, document: PromptDocument) -> None:
        global_payload = dict(document)
        cases = global_payload.get("cases", {})
        if "cases" in global_payload:
            global_payload["cases"] = {}
        records = [("global", "", global_payload)]
        records.extend(("case", key, payload) for key, payload in cases.items())
        self._connection.execute(
            text("""
                INSERT INTO prompt_documents (scope, scope_key, payload)
                VALUES (:scope, :key, CAST(:payload AS jsonb))
                ON CONFLICT (scope, scope_key) DO UPDATE
                SET payload = EXCLUDED.payload, updated_at = now()
                WHERE prompt_documents.payload IS DISTINCT FROM EXCLUDED.payload
            """),
            [
                {
                    "scope": scope,
                    "key": key,
                    "payload": json.dumps(payload, ensure_ascii=False, allow_nan=False),
                }
                for scope, key, payload in records
            ],
        )
        self._connection.execute(
            text("""
                DELETE FROM prompt_documents
                WHERE scope = 'case' AND NOT (scope_key = ANY(CAST(:keys AS text[])))
            """),
            {"keys": list(cases)},
        )


class PostgresPromptRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[PromptTransaction]:
        with self._engine.begin() as connection:
            if write:
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _WRITE_LOCK})
            yield PromptTransaction(connection)
