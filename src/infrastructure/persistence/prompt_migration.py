"""Проверка, импорт и экспорт JSON с промптами. Импорт записывает только в пустую БД."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from infrastructure.config import get_settings
from infrastructure.llm.prompt_store import PROMPT_SCHEMA_VERSION
from infrastructure.persistence.postgres_prompts import (
    PostgresPromptRepository,
    PromptDocument,
    database_engine,
)


def _unique_object(pairs: list[tuple[str, Any]]) -> PromptDocument:
    result: PromptDocument = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("В JSON обнаружен повторяющийся ключ")
        result[key] = value
    return result


def read_source(path: Path) -> PromptDocument:
    document = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
    if not isinstance(document, dict) or not document:
        raise ValueError("Файл промптов должен содержать непустой JSON-объект")
    version = document.get("version", PROMPT_SCHEMA_VERSION)
    if type(version) is not int or not 1 <= version <= PROMPT_SCHEMA_VERSION:
        raise ValueError("Неподдерживаемая версия JSON промптов")
    if "system_prompt" in document and not isinstance(document["system_prompt"], str):
        raise ValueError("Поле system_prompt должно быть строкой")
    if document.get("templates") is not None and not isinstance(document["templates"], dict):
        raise ValueError("Поле templates должно быть объектом")
    cases = document.get("cases", {})
    if not isinstance(cases, dict) or any(
        not key.strip() or not isinstance(payload, dict) for key, payload in cases.items()
    ):
        raise ValueError("Поле cases должно содержать объекты кейсов с непустыми ключами")
    for case in cases.values():
        for field in ("mode_prompts", "stage_director_prompts"):
            if case.get(field) is not None and not isinstance(case[field], dict):
                raise ValueError(f"Поле {field} должно быть объектом")
    return document


def _same_document(current: PromptDocument | None, source: PromptDocument | None) -> bool:
    return json.dumps(current, sort_keys=True) == json.dumps(source, sort_keys=True)


def import_source(repository: PostgresPromptRepository, document: PromptDocument) -> bool:
    """Сверить содержимое до коммита. Вернуть False при повторном импорте тех же данных."""
    with repository.transaction(write=True) as tx:
        current = tx.read()
        if current is not None:
            if _same_document(current, document):
                return False
            raise ValueError("В БД уже есть отличающиеся промпты. Импорт остановлен.")
        tx.write(document)
        if not _same_document(tx.read(), document):
            raise ValueError("Данные в БД отличаются от JSON. Импорт отменён.")
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "import", "verify", "export"))
    parser.add_argument("--file", type=Path, help="JSON-файл. По умолчанию PROMPTS_PATH.")
    args = parser.parse_args(argv)
    settings = get_settings()
    path = args.file or settings.prompts_file
    try:
        if args.action == "export" and args.file is None:
            raise ValueError("Для экспорта укажите новый путь через --file")
        source = read_source(path) if args.action != "export" else None
        if args.action == "check":
            assert source is not None
            print(f"JSON проверен. Кейсов: {len(source.get('cases', {}))}.")
            return 0

        engine = database_engine(settings.database_url.get_secret_value())
        try:
            repository = PostgresPromptRepository(engine)
            if args.action == "import":
                assert source is not None
                imported = import_source(repository, source)
                print("Импорт и сверка завершены." if imported else "Тот же JSON уже в базе.")
            else:
                with repository.transaction() as tx:
                    stored = tx.read()
                if stored is None:
                    raise ValueError("В базе ещё нет промптов")
                if args.action == "verify":
                    if not _same_document(stored, source):
                        raise ValueError("Промпты в БД отличаются от указанного JSON")
                    print(f"Сверка пройдена. Кейсов: {len(stored.get('cases', {}))}.")
                else:
                    with path.open("x", encoding="utf-8") as output:
                        json.dump(stored, output, ensure_ascii=False, indent=2)
                        output.write("\n")
                    print("Экспорт PostgreSQL в новый JSON завершён.")
        finally:
            engine.dispose()
    except (json.JSONDecodeError, UnicodeError):
        print("Ошибка: файл не является корректным JSON в UTF-8.", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "Ошибка PostgreSQL. Проверьте подключение и выполнение alembic upgrade head.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
