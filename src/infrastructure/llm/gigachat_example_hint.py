"""Отдельный GigaChat-запрос для разбора реплики в EXAMPLE и PRACTICE."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from domain.states import Mode
from domain.types import ChatMessage, ExampleHint, ExampleHintRecord
from infrastructure.content.case_loader import load_case, resolve_case_id
from infrastructure.content.registry import case_product_name
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    EXAMPLE_HINT_RESPONSE_FORMAT,
    PRACTICE_HINT_PROMPT,
)

if TYPE_CHECKING:
    from gigachat import GigaChat

    from infrastructure.llm.prompt_store import PromptStore


class GigaChatExampleHintGenerator:
    def __init__(self, client: GigaChat, *, prompt_store: PromptStore | None = None) -> None:
        self._client = client
        self._prompts = prompt_store

    async def generate(
        self,
        *,
        case_id: str,
        dialogue: tuple[ChatMessage, ...],
        previous_hints: tuple[ExampleHintRecord, ...],
        mode: Mode = Mode.EXAMPLE,
    ) -> ExampleHint | None:
        from gigachat.models import Chat, Messages, MessagesRole

        if mode is Mode.PRACTICE and (not dialogue or dialogue[-1].role != "user"):
            return None

        case_id = resolve_case_id(case_id)
        instructions, model = DEFAULT_EXAMPLE_HINT_PROMPT, None
        if self._prompts is not None:
            instructions, model = await asyncio.to_thread(
                self._prompts.get_example_hint_settings, case_id
            )
        context = {
            "case": case_product_name(case_id),
            "facts": load_case(case_id).facts,
            "dialogue": [asdict(message) for message in dialogue],
            "previous_hints": [asdict(record) for record in previous_hints],
        }
        if mode is Mode.PRACTICE:
            context["technique_reference"] = instructions
            instructions = PRACTICE_HINT_PROMPT
        payload = Chat(
            messages=[
                Messages(
                    role=MessagesRole.SYSTEM,
                    content=f"{instructions}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}",
                ),
                Messages(role=MessagesRole.USER, content=json.dumps(context, ensure_ascii=False)),
            ],
        )
        if model:
            payload.model = model
        response = await self._client.achat(payload)
        return _parse_hint(response.choices[0].message.content) if response.choices else None


def _parse_hint(raw: str | None) -> ExampleHint | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    technique = data.get("technique")
    move = data.get("move")
    text = data.get("text")
    if not isinstance(technique, str) or not isinstance(move, str) or not isinstance(text, str):
        return None
    technique, move, text = technique.strip(), move.strip(), text.strip()
    if not (0 < len(technique) <= 60 and 0 < len(move) <= 100 and 0 < len(text) <= 600):
        return None
    return ExampleHint(technique=technique, move=move, text=text)
