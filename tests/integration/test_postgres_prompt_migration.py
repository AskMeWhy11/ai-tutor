from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from alembic import command
from alembic.config import Config
from composition.app import create_app
from domain.states import FSMState, Mode
from infrastructure.config import Settings, get_settings
from infrastructure.llm.prompt_store import PromptStore
from infrastructure.persistence.postgres_prompts import PostgresPromptRepository, database_engine
from infrastructure.persistence.prompt_migration import import_source, read_source


@pytest.mark.integration
def test_imported_prompts_are_read_and_edited_in_postgres(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("AI_TUTOR_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("AI_TUTOR_TEST_POSTGRES_URL не настроен")

    schema = f"test_prompts_{uuid4().hex}"
    admin = database_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    test_url = admin.url.update_query_dict({"options": f"-csearch_path={schema}"})
    test_dsn = test_url.render_as_string(hide_password=False)
    engine = database_engine(test_dsn)
    try:
        with monkeypatch.context() as env:
            env.setenv("DATABASE_URL", test_dsn)
            get_settings.cache_clear()
            command.upgrade(Config("alembic.ini"), "head")

        source = tmp_path / "prompts.json"
        original = {
            "version": 10,
            "system_prompt": "Общий промпт",
            "templates": {"MENU": "Меню"},
            "cases": {
                "spin": {
                    "mode_prompts": {"example": "Кастомный пример {PRODUCT_NAME}"},
                    "start_notification_prompt": "Свой текст письма",
                    "custom_metadata": {"author": "Редактор"},
                },
            },
        }
        source.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        original_bytes = source.read_bytes()
        repository = PostgresPromptRepository(engine)
        with pytest.raises(SQLAlchemyError):
            import_source(repository, {**original, "cases": {"broken": {"text": "\0"}}})
        with repository.transaction() as tx:
            assert tx.read() is None
        assert import_source(repository, read_source(source))
        assert not import_source(repository, read_source(source))
        with pytest.raises(ValueError, match="отличающиеся"):
            import_source(repository, {**original, "system_prompt": "Другая версия"})
        with repository.transaction() as tx:
            assert tx.read() == original

        store = PromptStore(source, repository=repository)
        second_store = PromptStore(source, repository=repository)
        assert store.snapshot("spin").mode_prompts[Mode.EXAMPLE] == (
            "Кастомный пример {PRODUCT_NAME}"
        )
        assert "{PRODUCT_NAME}" not in store.get_mode_prompt(Mode.EXAMPLE, "spin")
        assert store.snapshot("spin").start_notification_prompt == "Свой текст письма"

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(store.set_template, FSMState.MENU, "Новое меню")
            second = executor.submit(second_store.set_template, FSMState.FINISH, "Новый финал")
            first.result()
            second.result()

        assert store.get_template(FSMState.MENU) == "Новое меню"
        assert second_store.get_template(FSMState.FINISH) == "Новый финал"

        settings = Settings.model_validate(
            {
                "prompts_backend": "postgres",
                "database_url": test_dsn,
                "prompts_path": str(source),
                "tts_cache_dir": str(tmp_path / "tts"),
                "salutespeech_enabled": False,
                "admin_username": "test-user",
                "admin_password": "test-only",
                "admin_cookie_secure": False,
            }
        )
        with TestClient(create_app(settings)) as client:
            login = client.post(
                "/admin/login",
                data={"username": "test-user", "password": "test-only"},
                follow_redirects=False,
            )
            assert login.status_code == 303
            page = client.get("/admin/prompts?case_id=spin")
            assert page.status_code == 200
            assert "Кастомный пример {PRODUCT_NAME}" in page.text
            saved = client.post(
                "/admin/prompts",
                data={"case_id": "spin", "mode__example": "Версия из админки"},
                follow_redirects=False,
            )
            assert saved.status_code == 303

        assert second_store.snapshot("spin").mode_prompts[Mode.EXAMPLE] == "Версия из админки"
        with repository.transaction() as tx:
            document = tx.read()
            assert document is not None
            assert document["cases"]["spin"]["custom_metadata"] == {"author": "Редактор"}
        assert source.read_bytes() == original_bytes
    finally:
        get_settings.cache_clear()
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def test_import_rejects_duplicate_keys(tmp_path: Path) -> None:
    source = tmp_path / "duplicate.json"
    source.write_text('{"version": 10, "cases": {}, "cases": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="повторяющийся ключ"):
        read_source(source)
