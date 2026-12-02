"""Хранилище редактируемых промпт-шаблонов и системных промптов режимов.

Структура промптов:
- Глобальные (общие для всех кейсов): system_prompt, templates (служебные
  реплики FSM).
- Per-case (свои у каждого продукта): mode_prompts (TRAINING/EXAMPLE/
  PRACTICE/KNOWLEDGE, LEARNING_CHECK — этап TRAINING), stage_director_prompts,
  example_hint_prompt, example_sales_prompt.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from domain.states import FSMState, Mode
from infrastructure.content.registry import DEFAULT_CASE_ID, editable_case_ids
from infrastructure.llm.content_render import LEGACY_PLACEHOLDERS, apply_profile, render_prompt
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    DEFAULT_EXAMPLE_SALES_PROMPT,
    default_client_check_sales_prompt,
    default_customer_profile_system_prompt,
    default_customer_profile_user_prompt,
    default_employee_check_sales_prompt,
    default_finish_notification_result_checklist_system_prompt,
    default_finish_notification_result_checklist_user_prompt,
    default_finish_notification_result_message_prompt,
    default_mentor_dialogue_completed_prompt,
    default_mode_prompts,
    default_stage_director_prompts,
    default_start_notification_prompt,
)

if TYPE_CHECKING:
    from infrastructure.persistence.postgres_prompts import PostgresPromptRepository

__all__ = [
    "DYNAMIC_STATES",
    "EDITABLE_STATES",
    "PROMPT_SCHEMA_VERSION",
    "PromptSnapshot",
    "PromptStore",
    "default_templates",
]

logger = logging.getLogger(__name__)

DYNAMIC_STATES: Final[frozenset[FSMState]] = frozenset(
    {
        FSMState.TRAINING,
        FSMState.TRAINING_QUIZ,
        FSMState.TRAINING_EXPLAIN,
        FSMState.EXAMPLE,
        FSMState.PRACTICE,
        FSMState.PRACTICE_PARTIAL,
        FSMState.KNOWLEDGE,
    }
)

EDITABLE_STATES: Final[tuple[FSMState, ...]] = tuple(s for s in FSMState if s not in DYNAMIC_STATES)

# v6: mode_prompts/quiz_prompt хранятся как шаблоны с плейсхолдерами
#     {FACTS}/{DIALOGUES}; контент подставляется при чтении (render_prompt).
# v7: stage_director_prompt переехал из глобального поля в per-case bundle
#     (свой вариант для продуктов-техник продаж и для cc_novichok).
# v8: плейсхолдеры переименованы в эталонный нейминг ({PRODUCT_DETAILS}/
#     {REAL_DIALOGUES}/{PRODUCT_NAME}); в bundle добавлены промпты
#     create-customer-profile (system/user-пара).
# v9: stage_director_prompt разделён по режимам: stage_director_prompts
#     (TRAINING/EXAMPLE/PRACTICE/KNOWLEDGE). При миграции общий текст
#     копируется во все 4 поля (без потери контента).
# v10: QUIZ больше не отдельный режим — этап LEARNING_CHECK внутри TRAINING.
#      quiz_prompt удалён; при миграции его текст дописывается секцией
#      «ЭТАП LEARNING_CHECK» в TRAINING-промпт (без потери контента).
PROMPT_SCHEMA_VERSION: Final[int] = 10
_SERVICE_FIELDS = (
    "start_notification_prompt",
    "client_check_sales_prompt",
    "employee_check_sales_prompt",
    "mentor_dialogue_completed_prompt",
    "finish_notification_result_message_prompt",
    "finish_notification_result_checklist_user_prompt",
    "finish_notification_result_checklist_system_prompt",
)


def default_templates() -> dict[FSMState, str]:
    return {
        FSMState.INIT: "Запускаю тренажёр...",
        FSMState.RESUME_PROMPT: (
            "Я нашёл твою прошлую сессию. Продолжим с того же места или начнём заново?"
        ),
        FSMState.MENU: "Выбери продукт, по которому хочешь потренироваться, и введи своё имя.",
        FSMState.WELCOME: "",
        FSMState.TRAINING_DONE: (
            "Отлично, теоретическую часть прошли. Теперь покажу, "
            "как это работает в живом диалоге с клиентом."
        ),
        FSMState.SKIP_WARNING_1: (
            "Ты ещё не проходил «Обучение». Пример будет понятнее, "
            "если сначала разобрать теорию. Точно хочешь пропустить?"
        ),
        FSMState.SKIP_WARNING_2: (
            "Ты ещё не проходил «Обучение». В практике без теории "
            "будет сложно. Точно хочешь пропустить?"
        ),
        FSMState.EXAMPLE_DONE: (
            "Образцовый диалог посмотрели. Готов попробовать сам? Я буду играть за клиента."
        ),
        FSMState.PRACTICE_EVAL: "Анализирую твой ответ...",
        FSMState.PRACTICE_SUCCESS: "Практику прошли — без слабых зон. Отличная работа!",
        FSMState.KNOWLEDGE_DONE: (
            "Слабые зоны подтянули. Предлагаю ещё раз пройти практику — "
            "теперь должно пойти увереннее."
        ),
        FSMState.FINISH: ("Обучение завершено. Молодец! Возвращайся, когда понадобится повторить."),
    }


def _merge_quiz_into_training(training: str, quiz: str) -> str:
    """Миграция v<10: контент квиз-промпта — секцией LEARNING_CHECK в TRAINING."""
    if not quiz.strip():
        return training
    return f"{training.rstrip()}\n\n=== ЭТАП LEARNING_CHECK (проверка знаний) ===\n{quiz.strip()}\n"


def _read_optional_prompt(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() and "\0" not in value else None


@dataclass(frozen=True, slots=True)
class PromptSnapshot:
    version: int
    system_prompt: str
    templates: dict[FSMState, str] = field(default_factory=dict)
    mode_prompts: dict[Mode, str] = field(default_factory=dict)
    stage_director_prompts: dict[Mode, str] = field(default_factory=dict)
    customer_profile_system_prompt: str = ""
    customer_profile_user_prompt: str = ""
    start_notification_prompt: str = ""
    client_check_sales_prompt: str = ""
    employee_check_sales_prompt: str = ""
    mentor_dialogue_completed_prompt: str = ""
    finish_notification_result_message_prompt: str = ""
    finish_notification_result_checklist_user_prompt: str = ""
    finish_notification_result_checklist_system_prompt: str = ""
    case_id: str = DEFAULT_CASE_ID
    example_hint_prompt: str = DEFAULT_EXAMPLE_HINT_PROMPT
    example_sales_prompt: str = DEFAULT_EXAMPLE_SALES_PROMPT


@dataclass(slots=True)
class _CaseBundle:
    mode_prompts: dict[Mode, str]
    stage_director_prompts: dict[Mode, str]
    customer_profile_system_prompt: str = ""
    customer_profile_user_prompt: str = ""
    start_notification_prompt: str = ""
    client_check_sales_prompt: str = ""
    employee_check_sales_prompt: str = ""
    mentor_dialogue_completed_prompt: str = ""
    finish_notification_result_message_prompt: str = ""
    finish_notification_result_checklist_user_prompt: str = ""
    finish_notification_result_checklist_system_prompt: str = ""
    # Активный сгенерированный профиль клиента ({CLIENT_*} для PRACTICE).
    # Обновляется при каждом старте практики, переиспользуется внутри сессии.
    customer_profile: dict[str, str] | None = None
    example_hint_prompt: str | None = None
    example_sales_prompt: str | None = None


class PromptStore:
    def __init__(
        self,
        path: Path,
        *,
        system_prompt_default: str = "",
        repository: PostgresPromptRepository | None = None,
    ) -> None:
        self._path = path
        self._repository = repository
        self._lock = threading.RLock()
        self._system_prompt: str = system_prompt_default
        self._mode_models: dict[Mode, str] = {}
        self._example_hint_model: str | None = None
        self._templates: dict[FSMState, str] = {}
        self._cases: dict[str, _CaseBundle] = {}
        self._loaded = False

    # ----- helpers -----

    @staticmethod
    def _resolve_case(case_id: str | None) -> str:
        return case_id if case_id else DEFAULT_CASE_ID

    def _bundle(self, case_id: str | None) -> _CaseBundle:
        cid = self._resolve_case(case_id)
        bundle = self._cases.get(cid)
        if bundle is None:
            bundle = _CaseBundle(
                mode_prompts=default_mode_prompts(cid),
                stage_director_prompts=default_stage_director_prompts(cid),
            )
            self._cases[cid] = bundle
        return bundle

    # ----- публичный API: глобальные -----

    def get_mode_models(self) -> dict[Mode, str]:
        mode_models, _ = self.get_model_overrides()
        return mode_models

    def get_model_overrides(self) -> tuple[dict[Mode, str], str | None]:
        with self._access():
            return self._mode_models.copy(), self._example_hint_model

    def get_mode_model(self, mode: Mode, default: str | None = None) -> str | None:
        with self._access():
            return self._mode_models.get(mode, default)

    def set_mode_model(self, mode: Mode, model: str | None) -> None:
        with self._access(write=True):
            if model:
                self._mode_models[mode] = model
            else:
                self._mode_models.pop(mode, None)

    def set_example_hint_model(self, model: str | None) -> None:
        with self._access(write=True):
            self._example_hint_model = (model or "").strip() or None

    def get_template(self, state: FSMState) -> str:
        with self._access():
            return self._templates.get(state, "")

    def set_template(self, state: FSMState, text: str) -> None:
        if state in DYNAMIC_STATES:
            raise ValueError(f"Состояние {state.value} динамическое — редактирование запрещено")
        with self._access(write=True):
            self._templates[state] = text

    def get_stage_director_prompt(self, mode: Mode, case_id: str | None = None) -> str:
        with self._access():
            template = self._bundle(case_id).stage_director_prompts.get(mode, "")
        return render_prompt(template, case_id)

    def restore_stage_director_prompt(self, mode: Mode, case_id: str | None = None) -> str:
        """Сбросить промпт судьи стадии режима к дефолту."""
        with self._access(write=True):
            cid = self._resolve_case(case_id)
            text = default_stage_director_prompts(cid)[mode]
            self._bundle(cid).stage_director_prompts[mode] = text
            return text

    # ----- публичный API: per-case -----

    def get_example_hint_settings(self, case_id: str) -> tuple[str, str | None]:
        """Вернуть инструкции для кейса и модель подсказок с наследованием от EXAMPLE."""
        with self._access():
            bundle = self._bundle(case_id)
            return (
                bundle.example_hint_prompt or DEFAULT_EXAMPLE_HINT_PROMPT,
                self._example_hint_model or self._mode_models.get(Mode.EXAMPLE),
            )

    def set_example_hint_prompt(self, case_id: str, text: str | None) -> None:
        """Сохранить инструкции или удалить настройку кейса при сбросе."""
        if text is not None and (not text.strip() or "\0" in text):
            raise ValueError("Введите непустой текст промпта без нулевых символов.")
        with self._access(write=True):
            self._bundle(case_id).example_hint_prompt = text

    def get_example_sales_settings(self, case_id: str) -> tuple[str, str]:
        """Вернуть правила оценщика и справочник техник из одной версии кейса."""
        with self._access():
            bundle = self._bundle(case_id)
            return (
                bundle.example_sales_prompt or DEFAULT_EXAMPLE_SALES_PROMPT,
                bundle.example_hint_prompt or DEFAULT_EXAMPLE_HINT_PROMPT,
            )

    def set_example_sales_prompt(self, case_id: str, text: str | None) -> None:
        """Сохранить инструкции оценщика или сбросить их к дефолту."""
        if text is not None and _read_optional_prompt(text) is None:
            raise ValueError("Введите непустой текст промпта без нулевых символов.")
        with self._access(write=True):
            self._bundle(case_id).example_sales_prompt = text

    def get_mode_prompt(self, mode: Mode, case_id: str | None = None) -> str:
        with self._access():
            bundle = self._bundle(case_id)
            template = bundle.mode_prompts.get(mode, "")
            profile = bundle.customer_profile
        rendered = render_prompt(template, case_id)
        if mode is Mode.PRACTICE:
            rendered = apply_profile(rendered, profile)
        return rendered

    def set_customer_profile(self, profile: Any, case_id: str | None = None) -> None:
        """Сохранить активный профиль клиента (объект с as_placeholders())."""
        values = dict(profile.as_placeholders())
        with self._access(write=True):
            self._bundle(case_id).customer_profile = values

    def get_customer_profile(self, case_id: str | None = None) -> dict[str, str] | None:
        with self._access():
            profile = self._bundle(case_id).customer_profile
            return dict(profile) if profile else None

    def get_customer_profile_prompts(self, case_id: str | None = None) -> tuple[str, str]:
        """(system, user) промпты create-customer-profile с подставленным контентом."""
        with self._access():
            cid = self._resolve_case(case_id)
            bundle = self._bundle(cid)
            system = (
                bundle.customer_profile_system_prompt or default_customer_profile_system_prompt(cid)
            )
            user = bundle.customer_profile_user_prompt or default_customer_profile_user_prompt(cid)
        return render_prompt(system, cid), render_prompt(user, cid)

    def restore_customer_profile_prompts(self, case_id: str | None = None) -> tuple[str, str]:
        """Сбросить промпты профиля клиента к дефолту."""
        with self._access(write=True):
            cid = self._resolve_case(case_id)
            bundle = self._bundle(cid)
            bundle.customer_profile_system_prompt = default_customer_profile_system_prompt(cid)
            bundle.customer_profile_user_prompt = default_customer_profile_user_prompt(cid)
            return bundle.customer_profile_system_prompt, bundle.customer_profile_user_prompt

    def replace_all(
        self,
        system_prompt: str,
        templates: dict[FSMState, str],
        mode_prompts: dict[Mode, str] | None = None,
        stage_director_prompts: dict[Mode, str] | None = None,
        customer_profile_system_prompt: str | None = None,
        customer_profile_user_prompt: str | None = None,
        case_id: str | None = None,
    ) -> None:
        """Сохранить глобальные промпты + per-case (mode/SD) для case_id."""
        with self._access(write=True):
            self._system_prompt = system_prompt
            self._templates = {s: t for s, t in templates.items() if s not in DYNAMIC_STATES}
            has_overrides = (
                mode_prompts is not None
                or stage_director_prompts is not None
                or customer_profile_system_prompt is not None
                or customer_profile_user_prompt is not None
            )
            if has_overrides:
                bundle = self._bundle(case_id)
                if mode_prompts is not None:
                    bundle.mode_prompts = {
                        m: t for m, t in mode_prompts.items() if isinstance(m, Mode)
                    }
                if stage_director_prompts is not None:
                    for m, text in stage_director_prompts.items():
                        if isinstance(m, Mode) and text.strip():
                            bundle.stage_director_prompts[m] = text
                if customer_profile_system_prompt is not None:
                    bundle.customer_profile_system_prompt = customer_profile_system_prompt
                if customer_profile_user_prompt is not None:
                    bundle.customer_profile_user_prompt = customer_profile_user_prompt

    def restore_mode_prompt(self, mode: Mode, case_id: str | None = None) -> str:
        """Сбросить промпт режима к дефолту (фактология из cases/<id>/)."""
        with self._access(write=True):
            cid = self._resolve_case(case_id)
            text = default_mode_prompts(cid)[mode]
            self._bundle(cid).mode_prompts[mode] = text
            return text

    def snapshot(self, case_id: str | None = None) -> PromptSnapshot:
        with self._access():
            cid = self._resolve_case(case_id)
            bundle = self._bundle(cid)
            tpls = {s: self._templates.get(s, "") for s in EDITABLE_STATES}
            modes = {m: bundle.mode_prompts.get(m, "") for m in Mode}
            return PromptSnapshot(
                version=PROMPT_SCHEMA_VERSION,
                system_prompt=self._system_prompt,
                templates=tpls,
                mode_prompts=modes,
                stage_director_prompts=dict(bundle.stage_director_prompts),
                example_hint_prompt=bundle.example_hint_prompt or DEFAULT_EXAMPLE_HINT_PROMPT,
                example_sales_prompt=bundle.example_sales_prompt or DEFAULT_EXAMPLE_SALES_PROMPT,
                customer_profile_system_prompt=(
                    bundle.customer_profile_system_prompt
                    or default_customer_profile_system_prompt(cid)
                ),
                customer_profile_user_prompt=(
                    bundle.customer_profile_user_prompt or default_customer_profile_user_prompt(cid)
                ),
                start_notification_prompt=(
                    bundle.start_notification_prompt or default_start_notification_prompt(cid)
                ),
                client_check_sales_prompt=(
                    bundle.client_check_sales_prompt or default_client_check_sales_prompt(cid)
                ),
                employee_check_sales_prompt=(
                    bundle.employee_check_sales_prompt or default_employee_check_sales_prompt(cid)
                ),
                mentor_dialogue_completed_prompt=(
                    bundle.mentor_dialogue_completed_prompt
                    or default_mentor_dialogue_completed_prompt(cid)
                ),
                finish_notification_result_message_prompt=(
                    bundle.finish_notification_result_message_prompt
                    or default_finish_notification_result_message_prompt(cid)
                ),
                finish_notification_result_checklist_user_prompt=(
                    bundle.finish_notification_result_checklist_user_prompt
                    or default_finish_notification_result_checklist_user_prompt(cid)
                ),
                finish_notification_result_checklist_system_prompt=(
                    bundle.finish_notification_result_checklist_system_prompt
                    or default_finish_notification_result_checklist_system_prompt(cid)
                ),
                case_id=cid,
            )

    # ----- внутреннее -----

    @contextmanager
    def _access(self, *, write: bool = False) -> Iterator[None]:
        with self._lock:
            if self._repository is None:
                self._ensure_file_loaded_unlocked()
                yield
                if write:
                    try:
                        self._flush_unlocked()
                    except OSError:
                        self._loaded = False
                        raise
                return

            with self._repository.transaction(write=write) as tx:
                document = tx.read()
                if document is None:
                    raise RuntimeError(
                        "Промпты в PostgreSQL не найдены. Сначала импортируйте JSON."
                    )
                self._load_document_unlocked(document)
                yield
                if write:
                    tx.write(self._document_unlocked(document))

    def _ensure_file_loaded_unlocked(self) -> None:
        if self._loaded:
            return
        if self._path.exists():
            self._load_unlocked()
        else:
            self._init_defaults_unlocked()
            self._flush_unlocked()
        self._loaded = True

    def _init_defaults_unlocked(self) -> None:
        self._templates = default_templates()
        self._cases = {
            cid: _CaseBundle(
                mode_prompts=default_mode_prompts(cid),
                stage_director_prompts=default_stage_director_prompts(cid),
            )
            for cid in editable_case_ids()
        }

    def _load_unlocked(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("Не удалось прочитать %s, использую дефолты", self._path)
            self._init_defaults_unlocked()
            return

        self._load_document_unlocked(raw)
        if raw.get("version", PROMPT_SCHEMA_VERSION) < PROMPT_SCHEMA_VERSION:
            self._flush_unlocked()

    def _load_document_unlocked(self, raw: dict[str, Any]) -> None:
        version = raw.get("version", PROMPT_SCHEMA_VERSION)
        if version != PROMPT_SCHEMA_VERSION:
            logger.warning(
                "Версия %s данных промптов != %s, объединяю с актуальной схемой",
                version,
                PROMPT_SCHEMA_VERSION,
            )
        # v<6: mode/quiz хранили отрендеренный контент. Сбрасываем их к
        # шаблонам с плейсхолдерами — контент теперь подставляется динамически.
        drop_case_prompts = version < 6
        # v<7: stage_director_prompt был глобальным полем — если он был
        # реально изменён администратором, сохраняем его как per-case
        # значение ТОЛЬКО для DEFAULT_CASE_ID (остальные кейсы получают
        # свежий per-case дефолт, включая новый вариант для техник продаж).
        legacy_sd_raw = raw.get("stage_director_prompt") if version < 7 else None
        legacy_sd = (
            legacy_sd_raw if isinstance(legacy_sd_raw, str) and legacy_sd_raw.strip() else None
        )

        self._system_prompt = str(raw.get("system_prompt", ""))
        models = raw.get("mode_models")
        self._mode_models = {}
        if isinstance(models, dict):
            for mode in Mode:
                model = models.get(mode.value)
                if isinstance(model, str) and model.strip():
                    self._mode_models[mode] = model.strip()
        hint_model = raw.get("example_hint_model")
        self._example_hint_model = (
            (hint_model.strip() or None) if isinstance(hint_model, str) else None
        )

        # --- глобальные templates ---
        loaded_tpls = raw.get("templates", {}) or {}
        merged_tpls = default_templates()
        if isinstance(loaded_tpls, dict):
            for key, value in loaded_tpls.items():
                try:
                    state = FSMState(key)
                except ValueError:
                    logger.warning("Неизвестный state %r — игнорирую", key)
                    continue
                if state in DYNAMIC_STATES:
                    continue
                merged_tpls[state] = str(value)
        self._templates = merged_tpls

        # --- per-case bundles ---
        cases_raw = raw.get("cases")
        if drop_case_prompts:
            self._cases = {
                cid: _CaseBundle(
                    mode_prompts=default_mode_prompts(cid),
                    stage_director_prompts=(
                        dict.fromkeys(Mode, legacy_sd)
                        if legacy_sd is not None and cid == DEFAULT_CASE_ID
                        else default_stage_director_prompts(cid)
                    ),
                )
                for cid in editable_case_ids()
            }
        elif isinstance(cases_raw, dict) and cases_raw:
            self._cases = self._load_cases_unlocked(cases_raw)
            if legacy_sd is not None and DEFAULT_CASE_ID in self._cases:
                self._cases[DEFAULT_CASE_ID].stage_director_prompts = dict.fromkeys(Mode, legacy_sd)
        else:
            # Миграция v4→v5: глобальные mode_prompts/quiz_prompt → DEFAULT_CASE_ID.
            self._cases = self._migrate_legacy_unlocked(raw, legacy_sd)

        if version < 8:
            self._migrate_placeholders_unlocked()

    def _migrate_placeholders_unlocked(self) -> None:
        """v8: legacy-плейсхолдеры в сохранённых текстах → эталонный нейминг."""

        def _fix(text: str) -> str:
            for old, new in LEGACY_PLACEHOLDERS.items():
                text = text.replace("{" + old + "}", "{" + new + "}")
            return text

        self._system_prompt = _fix(self._system_prompt)
        self._templates = {s: _fix(t) for s, t in self._templates.items()}
        for bundle in self._cases.values():
            bundle.mode_prompts = {m: _fix(t) for m, t in bundle.mode_prompts.items()}
            bundle.stage_director_prompts = {
                m: _fix(text) for m, text in bundle.stage_director_prompts.items()
            }

    def _load_cases_unlocked(self, cases_raw: dict[str, Any]) -> dict[str, _CaseBundle]:
        out: dict[str, _CaseBundle] = {}
        for cid in editable_case_ids():
            entry = cases_raw.get(cid)
            out[cid] = self._parse_bundle(cid, entry if isinstance(entry, dict) else None)
        # Кейсы из файла, которых нет в реестре, — сохраняем как есть.
        for cid, entry in cases_raw.items():
            if cid not in out and isinstance(entry, dict):
                out[cid] = self._parse_bundle(cid, entry)
        return out

    def _migrate_legacy_unlocked(
        self, raw: dict[str, Any], legacy_sd: str | None = None
    ) -> dict[str, _CaseBundle]:
        legacy_modes_raw = raw.get("mode_prompts", {}) or {}
        legacy_modes = self._parse_modes(
            DEFAULT_CASE_ID, legacy_modes_raw if isinstance(legacy_modes_raw, dict) else {}
        )
        legacy_quiz_raw = raw.get("quiz_prompt")
        legacy_quiz = (
            legacy_quiz_raw if isinstance(legacy_quiz_raw, str) and legacy_quiz_raw.strip() else ""
        )
        if legacy_quiz:
            legacy_modes[Mode.TRAINING] = _merge_quiz_into_training(
                legacy_modes.get(Mode.TRAINING, ""), legacy_quiz
            )
        legacy_stage_directors = (
            dict.fromkeys(Mode, legacy_sd)
            if legacy_sd is not None
            else default_stage_director_prompts(DEFAULT_CASE_ID)
        )
        out: dict[str, _CaseBundle] = {}
        for cid in editable_case_ids():
            if cid == DEFAULT_CASE_ID:
                out[cid] = _CaseBundle(
                    mode_prompts=legacy_modes,
                    stage_director_prompts=legacy_stage_directors,
                )
            else:
                out[cid] = _CaseBundle(
                    mode_prompts=default_mode_prompts(cid),
                    stage_director_prompts=default_stage_director_prompts(cid),
                )
        return out

    def _parse_bundle(self, case_id: str, entry: dict[str, Any] | None) -> _CaseBundle:
        if entry is None:
            return _CaseBundle(
                mode_prompts=default_mode_prompts(case_id),
                stage_director_prompts=default_stage_director_prompts(case_id),
            )
        modes_raw = entry.get("mode_prompts", {}) or {}
        modes = self._parse_modes(case_id, modes_raw if isinstance(modes_raw, dict) else {})
        # v<10: сохранённый quiz_prompt дописывается секцией LEARNING_CHECK
        # в TRAINING-промпт (контент не теряется). Если TRAINING остался
        # дефолтным — новый дефолт уже содержит секцию, merge не нужен.
        quiz_raw = entry.get("quiz_prompt")
        if isinstance(quiz_raw, str) and quiz_raw.strip():
            saved_training = modes.get(Mode.TRAINING, "")
            if "=== ЭТАП LEARNING_CHECK" not in saved_training:
                modes[Mode.TRAINING] = _merge_quiz_into_training(saved_training, quiz_raw)
        # v9: dict по режимам; v8 и старше: одна строка stage_director_prompt —
        # раскладывается во все 4 режима (без потери контента).
        sd_prompts = default_stage_director_prompts(case_id)
        sd_dict_raw = entry.get("stage_director_prompts")
        sd_legacy_raw = entry.get("stage_director_prompt")
        if isinstance(sd_dict_raw, dict):
            for key, value in sd_dict_raw.items():
                try:
                    m = Mode(key)
                except ValueError:
                    logger.warning("Неизвестный mode %r в stage_director_prompts", key)
                    continue
                text = str(value)
                if text.strip():
                    sd_prompts[m] = text
        elif isinstance(sd_legacy_raw, str) and sd_legacy_raw.strip():
            sd_prompts = dict.fromkeys(Mode, sd_legacy_raw)
        cp_sys_raw = entry.get("customer_profile_system_prompt")
        cp_sys = (
            cp_sys_raw
            if isinstance(cp_sys_raw, str) and cp_sys_raw.strip()
            else default_customer_profile_system_prompt(case_id)
        )
        cp_user_raw = entry.get("customer_profile_user_prompt")
        cp_user = (
            cp_user_raw
            if isinstance(cp_user_raw, str) and cp_user_raw.strip()
            else default_customer_profile_user_prompt(case_id)
        )
        profile_raw = entry.get("customer_profile")
        profile = (
            {str(k): str(v) for k, v in profile_raw.items()}
            if isinstance(profile_raw, dict) and profile_raw
            else None
        )
        return _CaseBundle(
            mode_prompts=modes,
            stage_director_prompts=sd_prompts,
            customer_profile_system_prompt=cp_sys,
            customer_profile_user_prompt=cp_user,
            customer_profile=profile,
            example_hint_prompt=_read_optional_prompt(entry.get("example_hint_prompt")),
            example_sales_prompt=_read_optional_prompt(entry.get("example_sales_prompt")),
            **{key: str(entry.get(key) or "") for key in _SERVICE_FIELDS},
        )

    @staticmethod
    def _parse_modes(case_id: str, loaded_modes: dict[str, Any]) -> dict[Mode, str]:
        merged = default_mode_prompts(case_id)
        for key, value in loaded_modes.items():
            try:
                mode = Mode(key)
            except ValueError:
                logger.warning("Неизвестный mode %r — игнорирую", key)
                continue
            text = str(value)
            if text.strip():
                merged[mode] = text
        return merged

    def _document_unlocked(self, previous: dict[str, Any] | None = None) -> dict[str, Any]:
        previous = previous or {}
        cases = {}
        for cid, bundle in self._cases.items():
            existing = dict(previous.get("cases", {}).get(cid, {}))
            # Эти поля уже перенесены в актуальные промпты при чтении старой версии.
            existing.pop("quiz_prompt", None)
            existing.pop("stage_director_prompt", None)
            for key, prompt in (
                ("example_hint_prompt", bundle.example_hint_prompt),
                ("example_sales_prompt", bundle.example_sales_prompt),
            ):
                if prompt is None:
                    existing.pop(key, None)
                else:
                    existing[key] = prompt
            modes = {**(existing.get("mode_prompts") or {})}
            directors = {**(existing.get("stage_director_prompts") or {})}
            modes.update({m.value: bundle.mode_prompts.get(m, "") for m in Mode})
            directors.update({m.value: bundle.stage_director_prompts.get(m, "") for m in Mode})
            cases[cid] = {
                **existing,
                "mode_prompts": modes,
                "stage_director_prompts": directors,
                "customer_profile_system_prompt": bundle.customer_profile_system_prompt,
                "customer_profile_user_prompt": bundle.customer_profile_user_prompt,
                "customer_profile": bundle.customer_profile,
                **{key: getattr(bundle, key) for key in _SERVICE_FIELDS},
            }
        document = {
            **previous,
            "version": PROMPT_SCHEMA_VERSION,
            "system_prompt": self._system_prompt,
            "mode_models": {mode.value: model for mode, model in self._mode_models.items()},
            "templates": {
                **(previous.get("templates") or {}),
                **{s.value: self._templates.get(s, "") for s in EDITABLE_STATES},
            },
            "cases": cases,
        }
        if self._example_hint_model is None:
            document.pop("example_hint_model", None)
        else:
            document["example_hint_model"] = self._example_hint_model
        return document

    def _flush_unlocked(self) -> None:
        payload = self._document_unlocked()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path)
