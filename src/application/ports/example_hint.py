"""Независимый генератор учебных разборов в EXAMPLE и PRACTICE."""

from __future__ import annotations

from typing import Protocol

from domain.states import Mode
from domain.types import ChatMessage, ExampleHint, ExampleHintRecord


class ExampleHintGenerator(Protocol):
    async def generate(
        self,
        *,
        case_id: str,
        dialogue: tuple[ChatMessage, ...],
        previous_hints: tuple[ExampleHintRecord, ...],
        mode: Mode = Mode.EXAMPLE,
    ) -> ExampleHint | None:
        """Разобрать последнюю реплику сотрудника, если в ней есть учебный приём."""
        ...
