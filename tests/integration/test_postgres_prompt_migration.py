from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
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
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    DEFAULT_EXAMPLE_SALES_PROMPT,
)
from infrastructure.llm.prompt_store import PromptStore
from infrastructure.persistence.postgres_prompts import PostgresPromptRepository, database_engine
from infrastructure.persistence.prompt_migration import import_source, main, read_source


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
            "mode_models": {"example": "GigaChat-2"},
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
        assert store.snapshot("spin").example_hint_prompt == DEFAULT_EXAMPLE_HINT_PROMPT
        assert store.snapshot("spin").example_sales_prompt == DEFAULT_EXAMPLE_SALES_PROMPT
        assert store.get_example_hint_settings("spin")[1] == "GigaChat-2"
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
        hint_prompt = "Показывай только проблемные вопросы."
        hint_url = "/admin/prompts/spin/example-hint"
        hint_model_url = "/admin/models/example-hint"
        sales_prompt = "Проверь, уместен ли следующий шаг после отказа клиента."
        sales_url = "/admin/prompts/spin/example-sales-evaluator"
        exported = tmp_path / "exported.json"
        app = create_app(settings)
        with TestClient(app) as client:
            app.state.gigachat_client = SimpleNamespace(
                aget_models=AsyncMock(
                    return_value=SimpleNamespace(data=[SimpleNamespace(id_="GigaChat-2-Max")])
                )
            )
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

            saved_hint = client.post(hint_url, data={"example_hint_prompt": hint_prompt})
            assert saved_hint.status_code == 200
            assert hint_prompt in saved_hint.text
            assert second_store.snapshot("spin").example_hint_prompt == hint_prompt
            assert second_store.snapshot("cc_novichok").example_hint_prompt == (
                DEFAULT_EXAMPLE_HINT_PROMPT
            )

            saved_sales = client.post(sales_url, data={"example_sales_prompt": sales_prompt})
            assert saved_sales.status_code == 200
            assert sales_prompt in saved_sales.text
            assert second_store.get_example_sales_settings("spin") == (sales_prompt, hint_prompt)

            saved_hint_model = client.post(
                hint_model_url, data={"case_id": "spin", "model": "GigaChat-2-Max"}
            )
            assert saved_hint_model.status_code == 200
            assert second_store.get_example_hint_settings("spin") == (hint_prompt, "GigaChat-2-Max")
            assert second_store.get_mode_model(Mode.EXAMPLE) == "GigaChat-2"

            with monkeypatch.context() as env:
                env.setenv("DATABASE_URL", test_dsn)
                get_settings.cache_clear()
                assert main(["export", "--file", str(exported)]) == 0
            get_settings.cache_clear()

            assert client.post(f"{sales_url}/restore").status_code == 200
            assert second_store.get_example_sales_settings("spin") == (
                DEFAULT_EXAMPLE_SALES_PROMPT,
                hint_prompt,
            )
            restored = client.post(f"{hint_url}/restore")
            assert restored.status_code == 200
            assert second_store.get_example_hint_settings("spin") == (
                DEFAULT_EXAMPLE_HINT_PROMPT,
                "GigaChat-2-Max",
            )
            assert client.post(hint_model_url, data={"model": ""}).status_code == 200
            assert second_store.get_example_hint_settings("spin") == (
                DEFAULT_EXAMPLE_HINT_PROMPT,
                "GigaChat-2",
            )

        assert second_store.snapshot("spin").mode_prompts[Mode.EXAMPLE] == "Версия из админки"
        with repository.transaction() as tx:
            document = tx.read()
            assert document is not None
            assert "example_hint_model" not in document
            assert "example_hint_prompt" not in document["cases"]["spin"]
            assert "example_sales_prompt" not in document["cases"]["spin"]
            assert document["cases"]["spin"]["custom_metadata"] == {"author": "Редактор"}
        assert source.read_bytes() == original_bytes

        assert PromptStore(exported).get_example_hint_settings("spin") == (
            hint_prompt,
            "GigaChat-2-Max",
        )
        assert PromptStore(exported).get_example_sales_settings("spin") == (
            sales_prompt,
            hint_prompt,
        )
        # Имитация восстановления резервной копии в пустой тестовой схеме.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM prompt_documents"))
        assert import_source(repository, read_source(exported))
        assert second_store.get_example_hint_settings("spin") == (hint_prompt, "GigaChat-2-Max")
        assert second_store.get_example_sales_settings("spin") == (sales_prompt, hint_prompt)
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
