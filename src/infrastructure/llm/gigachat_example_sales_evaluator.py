"""Отдельный GigaChat-запрос для оценки применения техники продаж в EXAMPLE."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import TYPE_CHECKING, cast

from domain.types import ChatMessage, ExampleSalesAssessment, SalesTechniqueVerdict
from infrastructure.content.case_loader import load_case, resolve_case_id
from infrastructure.content.registry import case_product_name
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    DEFAULT_EXAMPLE_SALES_PROMPT,
    EXAMPLE_SALES_CONTRACT,
)

if TYPE_CHECKING:
    from gigachat import GigaChat

    from infrastructure.llm.prompt_store import PromptStore

_VERDICTS = frozenset({"appropriate", "partly_appropriate", "inappropriate", "not_used"})


class GigaChatExampleSalesEvaluator:
    def __init__(self, client: GigaChat, *, prompt_store: PromptStore | None = None) -> None:
        self._client = client
        self._prompts = prompt_store

    async def evaluate(
        self, *, case_id: str, dialogue: tuple[ChatMessage, ...]
    ) -> ExampleSalesAssessment | None:
        from gigachat.models import Chat, Messages, MessagesRole

        if not dialogue or dialogue[-1].role != "assistant":
            return None

        case_id = resolve_case_id(case_id)
        instructions, reference = DEFAULT_EXAMPLE_SALES_PROMPT, DEFAULT_EXAMPLE_HINT_PROMPT
        if self._prompts is not None:
            instructions, reference = await asyncio.to_thread(
                self._prompts.get_example_sales_settings, case_id
            )
        context = json.dumps(
            {
                "case": case_product_name(case_id),
                "facts": load_case(case_id).facts,
                "dialogue": [asdict(message) for message in dialogue],
                "technique_reference": reference,
            },
            ensure_ascii=False,
        )
        payload = Chat(
            messages=[
                Messages(
                    role=MessagesRole.SYSTEM,
                    content=f"{instructions}\n\n{EXAMPLE_SALES_CONTRACT}",
                ),
                Messages(role=MessagesRole.USER, content=context),
            ],
        )
        response = await self._client.achat(payload)
        return _parse_assessment(response.choices[0].message.content) if response.choices else None


def _parse_assessment(raw: str | None) -> ExampleSalesAssessment | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    verdict = data.get("verdict")
    technique = data.get("technique")
    move = data.get("move")
    text = data.get("text")
    if not isinstance(verdict, str) or verdict not in _VERDICTS:
        return None
    if not isinstance(technique, str) or not isinstance(move, str) or not isinstance(text, str):
        return None
    technique, move, text = technique.strip(), move.strip(), text.strip()
    if not (len(technique) <= 60 and len(move) <= 100 and 0 < len(text) <= 600):
        return None
    if verdict == "not_used":
        if technique or move:
            return None
    elif not (technique and move):
        return None
    return ExampleSalesAssessment(cast("SalesTechniqueVerdict", verdict), technique, move, text)
