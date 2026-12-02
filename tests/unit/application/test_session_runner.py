"""Тесты SessionRunner."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from application.commands import ScenarioDone, SelectMode, StartSession, StartTraining, UserMessage
from application.effects import EmitHint, EmitSalesAssessment, EmitText, PersistSession, PlayAudio
from application.fsm_service import FSMService
from application.session_runner import SessionRunner
from domain.context import SessionContext
from domain.states import FSMState, Mode
from domain.types import (
    ChatMessage,
    ExampleHint,
    ExampleHintRecord,
    ExampleSalesAssessment,
    ExampleSalesAssessmentRecord,
)
from tests.fakes.in_memory_session_store import InMemorySessionStore


class _FakeAvatar:
    def __init__(self, message: str = "Hello") -> None:
        self.message = message
        self.calls: list[tuple[FSMState, SessionContext]] = []

    async def next_message(self, state: FSMState, ctx: SessionContext) -> str:
        self.calls.append((state, ctx))
        return self.message

    async def next_hint(self, state: FSMState, ctx: SessionContext) -> str | None:
        return None


class _StateAwareAvatar:
    """Аватар, чей текст зависит от состояния — удобно считать дубли."""

    async def next_message(self, state: FSMState, ctx: SessionContext) -> str:
        return f"MSG:{state.value}"

    async def next_hint(self, state: FSMState, ctx: SessionContext) -> str | None:
        return None


class _FakeTTS:
    extension = "wav"
    mime = "audio/wav"

    def __init__(self, audio: bytes | None = b"PCM") -> None:
        self.audio = audio

    async def synthesize(self, text: str) -> bytes | None:
        return self.audio


class _FakeCache:
    def __init__(self) -> None:
        self.put_calls: list[tuple[bytes, str]] = []

    async def put(self, audio: bytes, ext: str) -> str:
        self.put_calls.append((audio, ext))
        return "fake-key"


@pytest.mark.asyncio
async def test_dispatch_emits_avatar_text_for_initial_state() -> None:
    runner = SessionRunner(
        fsm=FSMService(),
        store=InMemorySessionStore(),
        avatar=_FakeAvatar("Привет!"),
    )
    sid = uuid4()
    result = await runner.dispatch(sid, StartSession())

    texts = [e for e in result.effects if isinstance(e, EmitText)]
    assert any(e.text == "Привет!" for e in texts)


@pytest.mark.asyncio
async def test_dispatch_persists_when_persist_effect_present() -> None:
    store = InMemorySessionStore()
    runner = SessionRunner(fsm=FSMService(), store=store, avatar=_FakeAvatar())
    sid = uuid4()
    result = await runner.dispatch(sid, StartSession())

    assert any(isinstance(e, PersistSession) for e in result.effects)
    snap = await store.load(sid)
    assert snap is not None


@pytest.mark.asyncio
async def test_dispatch_handles_avatar_failure_gracefully() -> None:
    class Boom:
        async def next_message(self, state: FSMState, ctx: SessionContext) -> str:
            raise RuntimeError("LLM down")

        async def next_hint(self, state: FSMState, ctx: SessionContext) -> str | None:
            return None

    runner = SessionRunner(fsm=FSMService(), store=InMemorySessionStore(), avatar=Boom())
    result = await runner.dispatch(uuid4(), StartSession())
    # FSM отработал, EmitText от аватара отсутствует.
    assert all(not isinstance(e, EmitText) for e in result.effects)


@pytest.mark.asyncio
async def test_dispatch_emits_play_audio_when_tts_returns_bytes() -> None:
    cache = _FakeCache()
    runner = SessionRunner(
        fsm=FSMService(),
        store=InMemorySessionStore(),
        avatar=_FakeAvatar("Hi"),
        tts=_FakeTTS(audio=b"AUDIO"),
        audio_cache=cache,
    )
    result = await runner.dispatch(uuid4(), StartSession())
    assert any(isinstance(e, PlayAudio) for e in result.effects)
    assert cache.put_calls == [(b"AUDIO", "wav")]


@pytest.mark.asyncio
async def test_dispatch_no_play_audio_when_tts_returns_none() -> None:
    runner = SessionRunner(
        fsm=FSMService(),
        store=InMemorySessionStore(),
        avatar=_FakeAvatar("Hi"),
        tts=_FakeTTS(audio=None),
        audio_cache=_FakeCache(),
    )
    result = await runner.dispatch(uuid4(), StartSession())
    assert all(not isinstance(e, PlayAudio) for e in result.effects)


@pytest.mark.asyncio
async def test_full_training_flow_via_runner() -> None:
    runner = SessionRunner(
        fsm=FSMService(),
        store=InMemorySessionStore(),
        avatar=_FakeAvatar(),
    )
    sid = uuid4()
    await runner.dispatch(sid, StartSession())
    res = await runner.dispatch(sid, StartTraining(employee_name="A", product_id="cc_novichok"))
    assert res.new_state is FSMState.WELCOME
    res = await runner.dispatch(sid, SelectMode(mode="training"))
    assert res.new_state is FSMState.TRAINING


@pytest.mark.asyncio
async def test_dispatch_without_avatar_yields_no_emit_text() -> None:
    runner = SessionRunner(fsm=FSMService(), store=InMemorySessionStore(), avatar=None)
    result = await runner.dispatch(uuid4(), StartSession())
    assert all(not isinstance(e, EmitText) for e in result.effects)


@pytest.mark.asyncio
async def test_learning_check_close_emits_training_done_reply_once() -> None:
    # Этап LEARNING_CHECK закрывает StageDirector: TRAINING_QUIZ → TRAINING_DONE
    # → EXAMPLE; реплика TRAINING_DONE уходит ровно один раз.
    from application.ports.stage_director import StageDecision

    class _QuizDoneDirector:
        async def decide(self, *, state: FSMState, ctx: SessionContext) -> StageDecision:
            if state is FSMState.TRAINING_QUIZ:
                return StageDecision(True, "learning_check_finished_success", "test")
            return StageDecision(False, "continue", "")

    store = InMemorySessionStore()
    sid = uuid4()
    await store.save(
        sid,
        FSMState.TRAINING_QUIZ,
        SessionContext(product_id="xpv", quiz_question_index=0),
    )
    runner = SessionRunner(
        fsm=FSMService(),
        store=store,
        avatar=_StateAwareAvatar(),
        stage_director=_QuizDoneDirector(),
    )

    result = await runner.dispatch(sid, UserMessage(text="мой ответ"))

    done_msgs = [
        e for e in result.effects if isinstance(e, EmitText) and e.text == "MSG:TRAINING_DONE"
    ]
    assert len(done_msgs) == 1, [e.text for e in result.effects if isinstance(e, EmitText)]
    snap = await store.load(sid)
    assert snap is not None and snap.state is FSMState.EXAMPLE


@pytest.mark.asyncio
async def test_example_hint_only_for_cc_novichok() -> None:
    # Подсказка «📌 …» (rationale cc_novichok) не должна показываться для
    # техник продаж.
    cc_hint = SessionRunner._build_hint(FSMState.EXAMPLE, SessionContext(product_id="cc_novichok"))
    assert isinstance(cc_hint, EmitHint)

    for pid in ("xpv", "spin", "pusk", "aida", "storytelling"):
        assert SessionRunner._build_hint(FSMState.EXAMPLE, SessionContext(product_id=pid)) is None


@pytest.mark.asyncio
async def test_example_feedback_follows_the_dialogue_without_reaching_the_avatar() -> None:
    hint = ExampleHint("SPIN", "Проблемный вопрос", "Здесь сотрудник уточняет трудность.")
    assessment = ExampleSalesAssessment(
        "appropriate", hint.technique, hint.move, "Уместный вопрос."
    )

    class Generator:
        def __init__(self) -> None:
            self.inputs: list[tuple[tuple[ChatMessage, ...], tuple[ExampleHintRecord, ...]]] = []

        async def generate(self, *, case_id, dialogue, previous_hints, mode):
            assert mode is Mode.EXAMPLE
            assert case_id == "spin"
            self.inputs.append((dialogue, previous_hints))
            await asyncio.sleep(0)  # Даём второму dispatch возможность начаться параллельно.
            return hint

    class Evaluator:
        def __init__(self) -> None:
            self.inputs: list[tuple[ChatMessage, ...]] = []

        async def evaluate(self, *, case_id, dialogue):
            assert case_id == "spin"
            self.inputs.append(dialogue)
            return assessment

    avatar = _FakeAvatar("Что мешает оплатить ремонт?")
    generator = Generator()
    evaluator = Evaluator()
    store = InMemorySessionStore()
    sid = uuid4()
    await store.save(sid, FSMState.EXAMPLE, SessionContext(product_id="spin"))
    runner = SessionRunner(
        FSMService(),
        store,
        avatar,
        example_hint_generator=generator,
        example_sales_evaluator=evaluator,
    )

    first, second = await asyncio.gather(
        runner.dispatch(sid, UserMessage(text="Машина сломалась.")),
        runner.dispatch(sid, UserMessage(text="До зарплаты две недели.")),
    )

    assert first.effects[-2:] == (
        EmitHint(hint.text, hint.technique, hint.move),
        EmitSalesAssessment(assessment),
    )
    assert generator.inputs[0] == (first.new_ctx.dialog_history, ())
    assert generator.inputs[1] == (second.new_ctx.dialog_history, (ExampleHintRecord(1, hint),))
    assert not avatar.calls[1][1].example_hints
    assert not avatar.calls[1][1].example_sales_assessments
    assert evaluator.inputs == [first.new_ctx.dialog_history, second.new_ctx.dialog_history]
    assert [message.role for message in avatar.calls[1][1].dialog_history] == [
        "user",
        "assistant",
        "user",
    ]
    snapshot = await store.load(sid)
    assert snapshot is not None
    assert snapshot.ctx.example_hints == (ExampleHintRecord(1, hint), ExampleHintRecord(3, hint))
    assert snapshot.ctx.example_sales_assessments == (
        ExampleSalesAssessmentRecord(1, assessment),
        ExampleSalesAssessmentRecord(3, assessment),
    )

    finished = await runner.dispatch(sid, ScenarioDone())
    assert not finished.new_ctx.example_hints
    assert not finished.new_ctx.example_sales_assessments
    assert len(generator.inputs) == 2
    assert len(evaluator.inputs) == 2


@pytest.mark.asyncio
async def test_example_generator_failure_keeps_avatar_reply() -> None:
    class Generator:
        async def generate(self, *, case_id, dialogue, previous_hints, mode):
            raise RuntimeError("provider unavailable")

    store = InMemorySessionStore()
    sid = uuid4()
    await store.save(sid, FSMState.EXAMPLE, SessionContext(product_id="cc_novichok"))
    runner = SessionRunner(
        FSMService(),
        store,
        _FakeAvatar("Реплика"),
        example_hint_generator=Generator(),
    )

    result = await runner.dispatch(sid, UserMessage(text="Ответ"))

    assert result.effects == (PersistSession(), EmitText("Реплика"))
    assert result.new_ctx.dialog_history[-1] == ChatMessage("assistant", "Реплика")
    assert not result.new_ctx.example_hints


@pytest.mark.asyncio
async def test_example_sales_evaluator_failure_keeps_the_reply_and_hint() -> None:
    hint = ExampleHint("SPIN", "Проблемный вопрос", "Уточняет трудность.")

    class Generator:
        async def generate(self, *, case_id, dialogue, previous_hints, mode):
            return hint

    class Evaluator:
        async def evaluate(self, *, case_id, dialogue):
            raise RuntimeError("provider unavailable")

    store = InMemorySessionStore()
    sid = uuid4()
    await store.save(sid, FSMState.EXAMPLE, SessionContext(product_id="spin"))
    runner = SessionRunner(
        FSMService(),
        store,
        _FakeAvatar("Реплика"),
        example_hint_generator=Generator(),
        example_sales_evaluator=Evaluator(),
    )

    result = await runner.dispatch(sid, UserMessage(text="Ответ"))

    assert result.effects == (
        PersistSession(),
        EmitText("Реплика"),
        EmitHint(hint.text, hint.technique, hint.move),
    )
    assert not result.new_ctx.example_sales_assessments
