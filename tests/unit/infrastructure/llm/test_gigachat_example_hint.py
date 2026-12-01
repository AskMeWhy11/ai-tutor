from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from domain.types import ChatMessage, ExampleHint, ExampleHintRecord
from infrastructure.llm.gigachat_example_hint import GigaChatExampleHintGenerator, _parse_hint

if TYPE_CHECKING:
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
    assert "последнюю реплику" in system.content
    assert "Первый разбор" not in system.content
    context = json.loads(data.content)
    assert context["dialogue"] == [{"role": "assistant", "text": dialogue[0].text}]
    assert context["previous_hints"][0]["hint"]["text"] == previous[0].hint.text
    assert "SPIN" in context["facts"]
    assert result == ExampleHint("SPIN", "Проблемный вопрос", "Уточнение трудности.")


@pytest.mark.parametrize(
    "raw",
    [None, "null", "ошибка", '{"technique":"SPIN","move":"","text":"Подсказка"}'],
)
def test_missing_or_invalid_analysis_is_ignored(raw: str | None) -> None:
    assert _parse_hint(raw) is None
