"""Порт оценщика техник продаж в режиме EXAMPLE."""

from __future__ import annotations

from typing import Protocol

from domain.types import ChatMessage, ExampleSalesAssessment


class ExampleSalesEvaluator(Protocol):
    async def evaluate(
        self, *, case_id: str, dialogue: tuple[ChatMessage, ...]
    ) -> ExampleSalesAssessment | None: ...
