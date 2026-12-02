from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from domain.states import Mode
from domain.types import ChatMessage, ExampleHint, ExampleHintRecord
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    EXAMPLE_HINT_RESPONSE_FORMAT,
)
from infrastructure.llm.gigachat_example_hint import GigaChatExampleHintGenerator, _parse_hint
from infrastructure.llm.prompt_store import PromptStore

if TYPE_CHECKING:
    from pathlib import Path

    from gigachat import GigaChat
    from gigachat.models import Chat


@pytest.mark.asyncio
async def test_hint_request_has_its_own_prompt_and_previous_analyses() -> None:
    class Client:
        payload: Chat

        async def achat(self, payload: Chat) -> SimpleNamespace:
            self.payload = payload
            raw = '{"technique":"SPIN","move":"Проблемный вопрос","text":"Уточнение трудности."}'
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw))])

    dialogue = (ChatMessage("assistant", "Чем раньше оплачивали такие расходы?"),)
    previous = (ExampleHintRecord(0, ExampleHint("SPIN", "Вопрос", "Первый разбор.")),)
    client = Client()
    generator = GigaChatExampleHintGenerator(cast("GigaChat", client))

    result = await generator.generate(case_id="spin", dialogue=dialogue, previous_hints=previous)

    system, data = client.payload.messages
    assert system.content == f"{DEFAULT_EXAMPLE_HINT_PROMPT}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}"
    assert "Первый разбор" not in system.content
    context = json.loads(data.content)
    assert context["dialogue"] == [{"role": "assistant", "text": dialogue[0].text}]
    assert context["previous_hints"][0]["hint"]["text"] == previous[0].hint.text
    assert "SPIN" in context["facts"]
    assert result == ExampleHint("SPIN", "Проблемный вопрос", "Уточнение трудности.")


@pytest.mark.asyncio
async def test_hint_reads_current_case_prompt_and_model(tmp_path: Path) -> None:
    class Client:
        payload: Chat

        async def achat(self, payload: Chat) -> SimpleNamespace:
            self.payload = payload
            return SimpleNamespace(choices=[])

    client = Client()
    store = PromptStore(tmp_path / "prompts.json")
    store.set_mode_model(Mode.EXAMPLE, "GigaChat-2-Max")
    generator = GigaChatExampleHintGenerator(cast("GigaChat", client), prompt_store=store)
    custom = "Находи только проблемные вопросы ({PRODUCT_NAME})."

    store.set_example_hint_prompt("spin", custom)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())
    assert client.payload.messages[0].content == f"{custom}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}"
    assert client.payload.model == "GigaChat-2-Max"
    assert "SPIN" in json.loads(client.payload.messages[1].content)["facts"]

    default = f"{DEFAULT_EXAMPLE_HINT_PROMPT}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}"
    await generator.generate(case_id="cc_novichok", dialogue=(), previous_hints=())
    system, data = client.payload.messages
    assert system.content == default
    assert all(
        technique in system.content for technique in ("SPIN", "ХПВ", "AIDA", "ПУСК", "Сторителлинг")
    )
    assert "Беспроцентный период" in json.loads(data.content)["facts"]

    store.set_example_hint_prompt("spin", None)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())
    assert client.payload.messages[0].content == default


@pytest.mark.parametrize(
    "raw",
    [None, "null", "ошибка", '{"technique":"SPIN","move":"","text":"Подсказка"}'],
)
def test_missing_or_invalid_analysis_is_ignored(raw: str | None) -> None:
    assert _parse_hint(raw) is None
