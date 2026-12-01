"""Независимый генератор учебных разборов в режиме EXAMPLE."""

from __future__ import annotations

from typing import Protocol

from domain.types import ChatMessage, ExampleHint, ExampleHintRecord


class ExampleHintGenerator(Protocol):
    async def generate(
        self,
        *,
        case_id: str,
        dialogue: tuple[ChatMessage, ...],
        previous_hints: tuple[ExampleHintRecord, ...],
    ) -> ExampleHint | None:
        """Разобрать последнюю реплику сотрудника, если в ней есть учебный приём."""
        ...
