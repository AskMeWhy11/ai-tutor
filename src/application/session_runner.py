"""SessionRunner — async-координатор обработки команд FSM.

В Срезе 2 все переходы между стадиями (TRAINING / EXAMPLE / PRACTICE /
KNOWLEDGE) принимает LLM через StageDirector. SessionRunner после каждой
UserMessage в режимной стадии:
  1) обновляет историю (FSMService),
  2) генерирует реплику аватара,
  3) вызывает StageDirector.decide(...) и при done=True эмитит соответствующую
     команду FSM, цепочкой авто-доводит сессию до следующего «активного»
     состояния (EXAMPLE_DONE→PRACTICE, KNOWLEDGE_DONE→EXAMPLE, ...).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Protocol
from uuid import UUID
from weakref import WeakValueDictionary

from application.commands import (
    Command,
    Continue,
    DialogDone,
    PracticeEvaluated,
    RepeatCycle,
    ScenarioDone,
    SubmitQuizAnswer,
    TheoryDone,
    UserMessage,
    WeakZonesSent,
    ZonesDone,
)
from application.effects import (
    Effect,
    EmitHint,
    EmitMessage,
    EmitSalesAssessment,
    EmitText,
    PersistSession,
    PlayAudio,
)
from application.fsm_service import FSMResult, FSMService
from application.ports.answer_checker import AnswerChecker
from application.ports.avatar import AvatarClient
from application.ports.customer_profile import CustomerProfileGenerator, CustomerProfileStore
from application.ports.example_hint import ExampleHintGenerator
from application.ports.example_sales_evaluator import ExampleSalesEvaluator
from application.ports.practice_evaluator import PracticeEvaluator
from application.ports.session_store import SessionStore
from application.ports.stage_director import StageDecision, StageDirector
from application.ports.tts_client import TTSClient
from domain.context import SessionContext
from domain.states import FSMState, Mode
from domain.types import (
    ZONE_ORDER,
    ChatMessage,
    ExampleHint,
    ExampleHintRecord,
    ExampleSalesAssessment,
    ExampleSalesAssessmentRecord,
)
from infrastructure.content.case_loader import resolve_case_id
from infrastructure.content.cc_novichok import EXAMPLE_DIALOGUE
from infrastructure.content.registry import DEFAULT_CASE_ID

__all__ = ["AudioCachePort", "SessionRunner"]

logger = logging.getLogger(__name__)
_SALES_HINT_TIMEOUT_SECONDS = 5.0
_EXAMPLE_SALES_TIMEOUT_SECONDS = 5.0

_MESSAGE_KEYS_RU: dict[str, str] = {
    "knowledge_locked_hint": (
        "Раздел «Знания» станет доступен после прохождения «Практики» — "
        "он прокачивает западающие зоны."
    ),
}

_HISTORY_STATES: frozenset[FSMState] = frozenset(
    {
        FSMState.TRAINING,
        # Этап LEARNING_CHECK — продолжение единого TRAINING-диалога.
        FSMState.TRAINING_QUIZ,
        FSMState.EXAMPLE,
        FSMState.PRACTICE,
        FSMState.KNOWLEDGE,
    }
)

# Стадии, где судья решает завершение через StageDirector.
_DIRECTED_STAGES: frozenset[FSMState] = frozenset(
    {
        FSMState.TRAINING,
        FSMState.TRAINING_QUIZ,
        FSMState.EXAMPLE,
        FSMState.PRACTICE,
        FSMState.KNOWLEDGE,
    }
)


class AudioCachePort(Protocol):
    async def put(self, audio: bytes, ext: str) -> str: ...


class SessionRunner:
    def __init__(
        self,
        fsm: FSMService,
        store: SessionStore,
        avatar: AvatarClient | None = None,
        tts: TTSClient | None = None,
        audio_cache: AudioCachePort | None = None,
        answer_checker: AnswerChecker | None = None,
        practice_evaluator: PracticeEvaluator | None = None,
        stage_director: StageDirector | None = None,
        customer_profile_generator: CustomerProfileGenerator | None = None,
        customer_profile_store: CustomerProfileStore | None = None,
        example_hint_generator: ExampleHintGenerator | None = None,
        example_sales_evaluator: ExampleSalesEvaluator | None = None,
    ) -> None:
        self._fsm = fsm
        self._store = store
        self._avatar = avatar
        self._tts = tts
        self._audio_cache = audio_cache
        self._answer_checker = answer_checker
        self._practice_evaluator = practice_evaluator
        self._stage_director = stage_director
        self._customer_profile_generator = customer_profile_generator
        self._customer_profile_store = customer_profile_store
        self._example_hint_generator = example_hint_generator
        self._example_sales_evaluator = example_sales_evaluator
        self._dispatch_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()

    # ------------------------------------------------------------------
    # Точка входа
    # ------------------------------------------------------------------

    async def dispatch(self, session_id: UUID, command: Command) -> FSMResult:
        lock = self._dispatch_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            return await self._dispatch(session_id, command)

    async def _dispatch(self, session_id: UUID, command: Command) -> FSMResult:
        snapshot = await self._store.load(session_id)
        if snapshot is None:
            state: FSMState = FSMState.INIT
            ctx = SessionContext()
        else:
            state = snapshot.state
            ctx = snapshot.ctx

        # 1) Базовый handle.
        result = self._fsm.handle(state, command, ctx)
        if any(isinstance(e, PersistSession) for e in result.effects):
            await self._store.save(session_id, result.new_state, result.new_ctx)

        cur_state = result.new_state
        cur_ctx = result.new_ctx

        # 1a) Если попали в PRACTICE_EVAL прямой командой (DialogDone) —
        # сразу зовём PracticeEvaluator и едем дальше по цепочке.
        eval_chain_effects: tuple[Effect, ...] = ()
        if (
            cur_state is FSMState.PRACTICE_EVAL
            and isinstance(command, DialogDone)
            and self._practice_evaluator is not None
        ):
            cur_state, cur_ctx, eval_chain_effects = await self._run_practice_eval_chain(
                session_id, cur_ctx
            )

        # 2) Реплика аватара.
        if (
            cur_state is FSMState.PRACTICE
            and isinstance(command, UserMessage)
            and len(cur_ctx.dialog_history) > len(ctx.dialog_history)
            and self._example_hint_generator is not None
        ):
            avatar_effects, ctx_after_avatar = await self._build_practice_turn(cur_ctx)
        else:
            avatar_effects, ctx_after_avatar = await self._build_avatar_effects(cur_state, cur_ctx)
        if ctx_after_avatar is not cur_ctx:
            await self._store.save(session_id, cur_state, ctx_after_avatar)
        cur_ctx = ctx_after_avatar

        # 3) StageDirector: решает, не пора ли закрыть стадию.
        director_effects: tuple[Effect, ...] = ()
        if (
            isinstance(command, UserMessage)
            and cur_state in _DIRECTED_STAGES
            and self._stage_director is not None
        ):
            cur_state, cur_ctx, director_effects = await self._run_stage_director_chain(
                session_id, state_before=state, state=cur_state, ctx=cur_ctx
            )

        # 4) Сборка эффектов.
        domain_effects = tuple(e for e in result.effects if not isinstance(e, PersistSession))
        resolved: list[Effect] = []
        for e in domain_effects:
            if isinstance(e, EmitMessage):
                text = _MESSAGE_KEYS_RU.get(e.key)
                if text:
                    resolved.append(EmitText(text=text))
                else:
                    logger.warning("EmitMessage с неизвестным ключом: %s", e.key)
            else:
                resolved.append(e)
        domain_effects = tuple(resolved)

        merged: tuple[Effect, ...] = (
            PersistSession(),
            *eval_chain_effects,
            *avatar_effects,
            *director_effects,
            *domain_effects,
        )
        return FSMResult(new_state=cur_state, new_ctx=cur_ctx, effects=merged)

    async def _run_practice_eval_chain(
        self,
        session_id: UUID,
        ctx: SessionContext,
    ) -> tuple[FSMState, SessionContext, tuple[Effect, ...]]:
        """PRACTICE_EVAL → PracticeEvaluator → авто-цепочка до KNOWLEDGE/FINISH."""
        assert self._practice_evaluator is not None
        try:
            weak = await self._practice_evaluator.evaluate(
                ctx.dialog_history, case_id=ctx.product_id or None
            )
        except Exception:
            logger.exception("practice_evaluator failed")
            return FSMState.PRACTICE_EVAL, ctx, ()

        cur_state, cur_ctx = await self._apply_cmd(
            session_id,
            FSMState.PRACTICE_EVAL,
            ctx,
            PracticeEvaluated(weak_zones=weak),
        )
        cur_state, cur_ctx, chain = await self._advance_chain(session_id, cur_state, cur_ctx)
        return cur_state, cur_ctx, tuple(chain)

    # ------------------------------------------------------------------
    # StageDirector + цепочка авто-команд
    # ------------------------------------------------------------------

    async def _run_stage_director_chain(
        self,
        session_id: UUID,
        *,
        state_before: FSMState,
        state: FSMState,
        ctx: SessionContext,
    ) -> tuple[FSMState, SessionContext, tuple[Effect, ...]]:
        """Спросить StageDirector. Если done — авто-эмитим команды до
        следующего «активного» состояния (EXAMPLE/PRACTICE/KNOWLEDGE/QUIZ/FINISH).
        """
        assert self._stage_director is not None

        try:
            decision = await self._stage_director.decide(state=state, ctx=ctx)
        except Exception:
            logger.exception("stage_director.decide failed")
            return state, ctx, ()

        if not decision.done:
            return state, ctx, ()

        logger.info(
            "stage_director: state=%s done outcome=%s reason=%s",
            state,
            decision.outcome,
            decision.reason,
        )

        effects: list[Effect] = []
        cur_state = state
        cur_ctx = ctx

        # 1) Эмитим первичную «закрывающую» команду стадии.
        first_cmd, special = self._build_close_command(state, decision)
        if first_cmd is None and special is None:
            return cur_state, cur_ctx, ()

        if special == "learning_check_done":
            # Закрываем квиз: фиксируем цель = текущий индекс + 1 и шлём
            # «правильный ответ» — FSM переходит TRAINING_QUIZ → TRAINING_DONE.
            forced = dataclasses.replace(
                cur_ctx, quiz_target_questions=cur_ctx.quiz_question_index + 1
            )
            await self._store.save(session_id, cur_state, forced)
            cur_state, cur_ctx = await self._apply_cmd(
                session_id, cur_state, forced, SubmitQuizAnswer(correct=True)
            )
        elif special == "practice_refused_eval":
            # PRACTICE refused → DialogDone + PracticeEvaluator (LLM сама
            # решит, какие зоны западают по куску диалога).
            cur_state, cur_ctx = await self._apply_cmd(session_id, cur_state, cur_ctx, DialogDone())
            weak = await self._eval_practice(cur_ctx)
            cur_state, cur_ctx = await self._apply_cmd(
                session_id, cur_state, cur_ctx, PracticeEvaluated(weak_zones=weak)
            )
        else:
            assert first_cmd is not None
            # Для PRACTICE accepted сначала DialogDone, потом нормальный eval.
            if state is FSMState.PRACTICE:
                cur_state, cur_ctx = await self._apply_cmd(
                    session_id, cur_state, cur_ctx, DialogDone()
                )
                weak = await self._eval_practice(cur_ctx)
                cur_state, cur_ctx = await self._apply_cmd(
                    session_id, cur_state, cur_ctx, PracticeEvaluated(weak_zones=weak)
                )
            else:
                cur_state, cur_ctx = await self._apply_cmd(
                    session_id, cur_state, cur_ctx, first_cmd
                )

        # 2) Авто-довод до следующего «активного» состояния.
        cur_state, cur_ctx, chain_effects = await self._advance_chain(
            session_id, cur_state, cur_ctx
        )
        effects.extend(chain_effects)

        return cur_state, cur_ctx, tuple(effects)

    @staticmethod
    def _build_close_command(
        state: FSMState, decision: StageDecision
    ) -> tuple[Command | None, str | None]:
        """Команда, закрывающая стадию по решению StageDirector.

        Возвращает (cmd, special). special — маркер нестандартной обработки.
        """
        if state is FSMState.TRAINING:
            if decision.outcome == "training_understood":
                return TheoryDone(), None
            return None, None

        if state is FSMState.TRAINING_QUIZ:
            # Оба финальных статуса LEARNING_CHECK закрывают теорию и ведут
            # к EXAMPLE (продуктовый сценарий одинаков; различие — в reason).
            if decision.outcome in (
                "learning_check_finished_success",
                "learning_check_finished_failed",
            ):
                return None, "learning_check_done"
            return None, None

        if state is FSMState.EXAMPLE:
            if decision.outcome in ("example_accepted", "example_refused_3x"):
                return ScenarioDone(), None
            return None, None

        if state is FSMState.PRACTICE:
            if decision.outcome == "practice_accepted":
                return DialogDone(), None
            if decision.outcome == "practice_refused":
                # Вариант B: всё равно идём через PRACTICE_EVAL.
                return None, "practice_refused_eval"
            return None, None

        if state is FSMState.KNOWLEDGE:
            if decision.outcome == "knowledge_understood":
                return ZonesDone(), None
            return None, None

        return None, None

    async def _advance_chain(
        self,
        session_id: UUID,
        state: FSMState,
        ctx: SessionContext,
    ) -> tuple[FSMState, SessionContext, list[Effect]]:
        """Автоматически проходит «технические» состояния без участия пользователя.

        Маршруты:
          TRAINING_DONE   → CONTINUE → EXAMPLE
          EXAMPLE_DONE    → CONTINUE → PRACTICE
          PRACTICE_PARTIAL→ WeakZonesSent → KNOWLEDGE
          KNOWLEDGE_DONE  → RepeatCycle → EXAMPLE
          PRACTICE_SUCCESS→ CONTINUE → FINISH

        На каждом шаге: эмитим реплику аватара (если есть), затем шлём команду.
        """
        effects: list[Effect] = []
        cur_state = state
        cur_ctx = ctx
        # Защита от бесконечного цикла.
        max_steps = 6
        for _ in range(max_steps):
            # Сначала озвучим состояние, если у него есть «статичная» реплика.
            avatar_effects, new_ctx = await self._build_avatar_effects(cur_state, cur_ctx)
            if new_ctx is not cur_ctx:
                await self._store.save(session_id, cur_state, new_ctx)
                cur_ctx = new_ctx
            effects.extend(avatar_effects)

            auto_cmd = self._auto_advance_command(cur_state)
            if auto_cmd is None:
                break

            cur_state, cur_ctx = await self._apply_cmd(session_id, cur_state, cur_ctx, auto_cmd)

        return cur_state, cur_ctx, effects

    @staticmethod
    def _auto_advance_command(state: FSMState) -> Command | None:
        if state is FSMState.TRAINING_DONE:
            return Continue()
        if state is FSMState.EXAMPLE_DONE:
            return Continue()
        if state is FSMState.PRACTICE_PARTIAL:
            return WeakZonesSent()
        if state is FSMState.KNOWLEDGE_DONE:
            return RepeatCycle()
        if state is FSMState.PRACTICE_SUCCESS:
            return Continue()
        return None

    async def _apply_cmd(
        self,
        session_id: UUID,
        state: FSMState,
        ctx: SessionContext,
        cmd: Command,
    ) -> tuple[FSMState, SessionContext]:
        try:
            res = self._fsm.handle(state, cmd, ctx)
        except Exception:
            logger.exception("auto-command %s failed in state=%s", type(cmd).__name__, state)
            return state, ctx
        if any(isinstance(e, PersistSession) for e in res.effects):
            await self._store.save(session_id, res.new_state, res.new_ctx)
        return res.new_state, res.new_ctx

    async def _eval_practice(self, ctx: SessionContext) -> tuple[str, ...]:
        if self._practice_evaluator is None:
            return ZONE_ORDER  # без оценщика считаем все зоны западающими
        try:
            return await self._practice_evaluator.evaluate(
                ctx.dialog_history, case_id=ctx.product_id or None
            )
        except Exception:
            logger.exception("practice_evaluator failed")
            return ZONE_ORDER

    # ------------------------------------------------------------------
    # Аватар
    # ------------------------------------------------------------------

    async def _build_avatar_effects(
        self,
        state: FSMState,
        ctx: SessionContext,
    ) -> tuple[tuple[Effect, ...], SessionContext]:
        if state is FSMState.PRACTICE and not ctx.dialog_history:
            await self._prepare_customer_profile(ctx)

        if self._avatar is None:
            return (), ctx
        avatar_ctx = ctx
        if ctx.example_hints or ctx.example_sales_assessments or ctx.practice_hints:
            avatar_ctx = dataclasses.replace(
                ctx, example_hints=(), example_sales_assessments=(), practice_hints=()
            )
        try:
            text = await self._avatar.next_message(state, avatar_ctx)
        except Exception:
            logger.exception("avatar.next_message failed for state=%s", state)
            return (), ctx
        if not text or not text.strip():
            return (), ctx

        avatar_fx: list[Effect] = [EmitText(text=text)]

        if self._tts is not None and self._audio_cache is not None:
            try:
                audio = await self._tts.synthesize(text)
            except Exception:
                logger.exception("tts.synthesize failed")
                audio = None
            if audio:
                key = await self._audio_cache.put(audio, self._tts.extension)
                avatar_fx.append(PlayAudio(url=f"/api/audio/{key}", mime=self._tts.mime))

        new_ctx = ctx
        if state in _HISTORY_STATES:
            new_history = (
                *ctx.dialog_history,
                ChatMessage(role="assistant", text=text),
            )
            new_ctx = dataclasses.replace(ctx, dialog_history=new_history)

        if state is FSMState.EXAMPLE:
            (hint, new_ctx), assessment = await asyncio.gather(
                self._build_example_hint(new_ctx),
                self._evaluate_example_sales(new_ctx),
            )
            if hint is not None:
                avatar_fx.append(hint)
            if assessment is not None:
                record = ExampleSalesAssessmentRecord(len(new_ctx.dialog_history) - 1, assessment)
                new_ctx = dataclasses.replace(
                    new_ctx, example_sales_assessments=(*new_ctx.example_sales_assessments, record)
                )
                avatar_fx.append(EmitSalesAssessment(assessment))

        return tuple(avatar_fx), new_ctx

    async def _build_practice_turn(
        self, ctx: SessionContext
    ) -> tuple[tuple[Effect, ...], SessionContext]:
        (effects, updated), hint = await asyncio.gather(
            self._build_avatar_effects(FSMState.PRACTICE, ctx),
            self._generate_sales_hint(Mode.PRACTICE, ctx),
        )
        if hint is None:
            return effects, updated

        record = ExampleHintRecord(message_index=len(ctx.dialog_history) - 1, hint=hint)
        updated = dataclasses.replace(updated, practice_hints=(*ctx.practice_hints, record))
        return (
            (*effects, EmitHint(hint.text, hint.technique, hint.move, message_role="user")),
            updated,
        )

    async def _prepare_customer_profile(self, ctx: SessionContext) -> None:
        """Старт практики: сгенерировать профиль клиента и сохранить в bundle.

        Профиль подставляется в {CLIENT_*} employee-промпта (PromptStore.
        get_mode_prompt) и переиспользуется до следующего старта практики.
        Ошибка генерации не блокирует практику — останутся нейтральные значения.
        """
        if self._customer_profile_generator is None or self._customer_profile_store is None:
            return
        case_id = ctx.product_id or None
        try:
            profile = await self._customer_profile_generator.generate(case_id=case_id)
            self._customer_profile_store.set_customer_profile(profile, case_id)
        except Exception:
            logger.exception("customer profile generation failed (case_id=%s)", case_id)

    async def _build_example_hint(
        self, ctx: SessionContext
    ) -> tuple[EmitHint | None, SessionContext]:
        if self._example_hint_generator is None:
            return self._build_hint(FSMState.EXAMPLE, ctx), ctx

        hint = await self._generate_sales_hint(Mode.EXAMPLE, ctx)
        if hint is None:
            return None, ctx
        record = ExampleHintRecord(message_index=len(ctx.dialog_history) - 1, hint=hint)
        updated = dataclasses.replace(ctx, example_hints=(*ctx.example_hints, record))
        return EmitHint(text=hint.text, technique=hint.technique, move=hint.move), updated

    async def _generate_sales_hint(self, mode: Mode, ctx: SessionContext) -> ExampleHint | None:
        if self._example_hint_generator is None:
            return None
        previous_hints = ctx.practice_hints if mode is Mode.PRACTICE else ctx.example_hints
        try:
            async with asyncio.timeout(_SALES_HINT_TIMEOUT_SECONDS):
                return await self._example_hint_generator.generate(
                    case_id=ctx.product_id,
                    dialogue=ctx.dialog_history,
                    previous_hints=previous_hints,
                    mode=mode,
                )
        except TimeoutError:
            logger.warning("sales hint generation timed out for mode=%s", mode)
        except Exception:
            logger.exception("sales hint generation failed for mode=%s", mode)
        return None

    async def _evaluate_example_sales(self, ctx: SessionContext) -> ExampleSalesAssessment | None:
        if self._example_sales_evaluator is None:
            return None
        try:
            async with asyncio.timeout(_EXAMPLE_SALES_TIMEOUT_SECONDS):
                return await self._example_sales_evaluator.evaluate(
                    case_id=ctx.product_id, dialogue=ctx.dialog_history
                )
        except TimeoutError:
            logger.warning("example sales evaluation timed out")
        except Exception:
            logger.exception("example sales evaluation failed")
        return None

    @staticmethod
    def _build_hint(state: FSMState, ctx: SessionContext) -> EmitHint | None:
        if state is not FSMState.EXAMPLE:
            return None
        # EXAMPLE_DIALOGUE (и его rationale-подсказки) — контент cc_novichok.
        # Для техник продаж подсказку не показываем.
        if resolve_case_id(ctx.product_id) != DEFAULT_CASE_ID:
            return None
        idx = ctx.cycle_count % len(ZONE_ORDER)
        zone = ZONE_ORDER[idx]
        turn = EXAMPLE_DIALOGUE.get(zone)
        if turn is None or not turn.rationale.strip():
            return None
        return EmitHint(text=turn.rationale)
