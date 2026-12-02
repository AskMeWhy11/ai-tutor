from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from domain.types import ChatMessage, ExampleSalesAssessment
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    DEFAULT_EXAMPLE_SALES_PROMPT,
    EXAMPLE_SALES_CONTRACT,
)
from infrastructure.llm.gigachat_example_sales_evaluator import (
    GigaChatExampleSalesEvaluator,
    _parse_assessment,
)
from infrastructure.llm.prompt_store import PromptStore

if TYPE_CHECKING:
    from pathlib import Path

    from gigachat import GigaChat
    from gigachat.models import Chat


@pytest.mark.asyncio
async def test_sales_evaluator_reads_the_current_instructions_and_reference(tmp_path: Path) -> None:
    expected = ExampleSalesAssessment(
        "inappropriate", "AIDA", "Действие", "Сотрудник предлагает заявку после явного отказа."
    )

    class Client:
        payload: Chat

        async def achat(self, payload: Chat) -> SimpleNamespace:
            self.payload = payload
            raw = json.dumps(
                {
                    "verdict": expected.verdict,
                    "technique": expected.technique,
                    "move": expected.move,
                    "text": expected.text,
                }
            )
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw))])

    client = Client()
    store = PromptStore(tmp_path / "prompts.json")
    store.set_example_hint_model("GigaChat-2-Max")
    evaluator = GigaChatExampleSalesEvaluator(cast("GigaChat", client), prompt_store=store)
    dialogue = (
        ChatMessage("user", "Нет, заявка мне не нужна."),
        ChatMessage("assistant", "Давайте всё же оформим заявку прямо сейчас."),
    )
    custom_reference = "Действие в AIDA — предложение конкретного следующего шага."
    store.set_example_hint_prompt("spin", custom_reference)

    assert await evaluator.evaluate(case_id="spin", dialogue=dialogue) == expected
    system, data = client.payload.messages
    context = json.loads(data.content)
    assert context["technique_reference"] == custom_reference
    assert "SPIN" in context["facts"]
    assert context["dialogue"] == [
        {"role": message.role, "text": message.text} for message in dialogue
    ]
    assert system.content == f"{DEFAULT_EXAMPLE_SALES_PROMPT}\n\n{EXAMPLE_SALES_CONTRACT}"
    assert client.payload.model is None

    custom_rules = "Проверяй, услышал ли сотрудник отказ, прежде чем оценивать действие."
    store.set_example_sales_prompt("spin", custom_rules)
    await evaluator.evaluate(case_id="spin", dialogue=dialogue)
    system, data = client.payload.messages
    assert system.content == f"{custom_rules}\n\n{EXAMPLE_SALES_CONTRACT}"
    assert json.loads(data.content)["technique_reference"] == custom_reference

    store.set_example_sales_prompt("spin", None)
    store.set_example_hint_prompt("spin", None)
    await evaluator.evaluate(case_id="spin", dialogue=dialogue)
    assert client.payload.messages[0].content == (
        f"{DEFAULT_EXAMPLE_SALES_PROMPT}\n\n{EXAMPLE_SALES_CONTRACT}"
    )
    assert json.loads(client.payload.messages[1].content)["technique_reference"] == (
        DEFAULT_EXAMPLE_HINT_PROMPT
    )


def test_not_used_requires_an_explanation_without_a_technique() -> None:
    assert _parse_assessment(
        '{"verdict":"not_used","technique":"","move":"","text":"Можно уточнить потребность."}'
    ) == ExampleSalesAssessment("not_used", "", "", "Можно уточнить потребность.")
    assert (
        _parse_assessment(
            '{"verdict":"not_used","technique":"SPIN","move":"","text":"Противоречивый ответ."}'
        )
        is None
    )
    assert (
        _parse_assessment(
            '{"verdict":"appropriate","technique":"","move":"","text":"Нет признаков техники."}'
        )
        is None
    )
    assert _parse_assessment("null") is None
