from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from domain.context import SessionContext
from domain.states import FSMState, Mode
from domain.types import ChatMessage, ExampleHint, ExampleHintRecord
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    EXAMPLE_HINT_RESPONSE_FORMAT,
    PRACTICE_HINT_PROMPT,
)
from infrastructure.llm.gigachat_avatar import GigaChatAvatar
from infrastructure.llm.gigachat_example_hint import GigaChatExampleHintGenerator, _parse_hint
from infrastructure.llm.prompt_store import PromptStore
from infrastructure.llm.stub_avatar import StubAvatar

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


@pytest.mark.asyncio
async def test_practice_hint_uses_example_definitions_to_analyze_the_user(tmp_path: Path) -> None:
    class Client:
        payload: Chat

        async def achat(self, payload: Chat) -> SimpleNamespace:
            self.payload = payload
            raw = '{"technique":"SPIN","move":"Проблемный вопрос","text":"Выясняет затруднение."}'
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw))])

    client = Client()
    store = PromptStore(tmp_path / "prompts.json")
    reference = "Сотруднику соответствует роль assistant. Проблемный вопрос выявляет трудность."
    store.set_example_hint_prompt("spin", reference)
    generator = GigaChatExampleHintGenerator(cast("GigaChat", client), prompt_store=store)
    opening = (ChatMessage("assistant", "Хочу найти подходящую карту."),)
    assert (
        await generator.generate(
            case_id="spin", dialogue=opening, previous_hints=(), mode=Mode.PRACTICE
        )
        is None
    )
    assert not hasattr(client, "payload")

    user_turn = ChatMessage("user", "Что вас не устраивает в нынешней карте?")
    result = await generator.generate(
        case_id="spin", dialogue=(*opening, user_turn), previous_hints=(), mode=Mode.PRACTICE
    )
    system, data = client.payload.messages
    assert system.content == f"{PRACTICE_HINT_PROMPT}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}"
    assert "последнюю реплику user" in system.content
    assert reference not in system.content
    context = json.loads(data.content)
    assert context["technique_reference"] == reference
    assert context["dialogue"][-1] == {"role": "user", "text": user_turn.text}
    assert result == ExampleHint("SPIN", "Проблемный вопрос", "Выясняет затруднение.")


@pytest.mark.asyncio
async def test_hint_model_override_only_changes_hint_request(tmp_path: Path) -> None:
    class Client:
        def __init__(self) -> None:
            self.models: list[str | None] = []

        async def achat(self, payload: Chat) -> SimpleNamespace:
            self.models.append(payload.model)
            return SimpleNamespace(choices=[])

    store = PromptStore(tmp_path / "prompts.json")
    client = Client()
    sdk = cast("GigaChat", client)
    avatar = GigaChatAvatar(
        client=sdk, prompt_store=store, fallback=StubAvatar(store), model="GigaChat"
    )
    generator = GigaChatExampleHintGenerator(sdk, prompt_store=store)
    ctx = SessionContext(product_id="spin")

    store.set_mode_model(Mode.EXAMPLE, "GigaChat-2")
    await avatar.next_message(FSMState.EXAMPLE, ctx)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())

    store.set_example_hint_model("GigaChat-2-Max")
    await avatar.next_message(FSMState.EXAMPLE, ctx)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())

    store.set_mode_model(Mode.EXAMPLE, "GigaChat-2-Pro")
    await avatar.next_message(FSMState.EXAMPLE, ctx)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())

    store.set_example_hint_model(None)
    await avatar.next_message(FSMState.EXAMPLE, ctx)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())

    store.set_mode_model(Mode.EXAMPLE, None)
    await avatar.next_message(FSMState.EXAMPLE, ctx)
    await generator.generate(case_id="spin", dialogue=(), previous_hints=())

    assert client.models == [
        "GigaChat-2",
        "GigaChat-2",
        "GigaChat-2",
        "GigaChat-2-Max",
        "GigaChat-2-Pro",
        "GigaChat-2-Max",
        "GigaChat-2-Pro",
        "GigaChat-2-Pro",
        "GigaChat",
        None,
    ]


@pytest.mark.parametrize(
    "raw",
    [None, "null", "ошибка", '{"technique":"SPIN","move":"","text":"Подсказка"}'],
)
def test_missing_or_invalid_analysis_is_ignored(raw: str | None) -> None:
    assert _parse_hint(raw) is None
