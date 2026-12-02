"""Эффекты — описания побочных действий, которые применяет внешний слой."""

from __future__ import annotations

from dataclasses import dataclass

from domain.types import ChatRole, ExampleSalesAssessment

__all__ = [
    "ClearSession",
    "Effect",
    "EmitHint",
    "EmitMessage",
    "EmitSalesAssessment",
    "EmitText",
    "PersistSession",
    "PlayAudio",
]


class Effect:
    """Маркерный базовый класс эффектов."""


@dataclass(frozen=True, slots=True)
class PersistSession(Effect):
    """Сохранить (state, ctx) в SessionStore."""


@dataclass(frozen=True, slots=True)
class ClearSession(Effect):
    """Удалить сохранённую сессию (forget / restart)."""


@dataclass(frozen=True, slots=True)
class EmitText(Effect):
    """Отправить реплику аватара в UI как текст."""

    text: str


@dataclass(frozen=True, slots=True)
class EmitHint(Effect):
    """Подсказка к реплике сотрудника в EXAMPLE или PRACTICE."""

    text: str
    technique: str = ""
    move: str = ""
    message_role: ChatRole = "assistant"


@dataclass(frozen=True, slots=True)
class EmitSalesAssessment(Effect):
    """Оценка применения техники продаж в предыдущей реплике EXAMPLE."""

    assessment: ExampleSalesAssessment


@dataclass(frozen=True, slots=True)
class EmitMessage(Effect):
    """Системное сообщение по ключу (i18n-friendly)."""

    key: str


@dataclass(frozen=True, slots=True)
class PlayAudio(Effect):
    """Воспроизвести аудио по URL (озвучка реплики)."""

    url: str
    mime: str
