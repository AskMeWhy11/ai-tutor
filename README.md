# AI-Tutor

[🇷🇺 Русский](#-русская-версия) · [🇬🇧 English](#-english-version) · [Тренажёр / Live app](https://fppzo.ru/)

---

<a id="-english-version"></a>

## 🇬🇧 English version

### Contents

- [What it is](#what-it-is)
- [EXAMPLE and PRACTICE hints](#example-and-practice-hints)
- [Current state](#current-state)
- [Architecture](#architecture)
- [Stack](#stack)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Repository structure](#repository-structure)
- [Cases and content](#cases-and-content)
- [Admin panel](#admin-panel)
- [HTTP API](#http-api)
- [FSM: domain model](#fsm-domain-model)
- [Development](#development)
- [Testing](#testing)
- [Deployment](#deployment)
- [Documentation](#documentation)
- [Roadmap](#roadmap)
- [License](#license)

---

### What it is

An AI mentor for training the bank's client managers to sell banking products in an interactive simulator format.

The employee trains to sell a banking product in the following modes:

| Mode | Who plays the AI role | Who plays the user role |
|---|---|---|
| **Training** (TRAINING) | Instructor | Student (answers the quiz) |
| **Example** (EXAMPLE) | Bank employee | Client |
| **Practice** (PRACTICE) | Client | Bank employee (evaluated by LLM) |
| **Knowledge** (KNOWLEDGE) | Instructor of weak zones | Student |

If Practice is unsuccessful, the loop **Example → Practice → Knowledge** runs until success. See [`docs/SCOPE.md`](docs/SCOPE.md) for details.

The simulator supports multiple cases (products / sales methodologies) — see [Cases and content](#cases-and-content).

#### EXAMPLE and PRACTICE hints

When AI plays the bank employee, a collapsible lightbulb card can appear inside its message. The card names the sales move and explains why it was used. Hover over the card or focus its header with the keyboard to see the sales technique beside or below the message.

A separate GigaChat client reads the dialogue, case facts, and earlier hints from the same dialogue. The GigaChat client that writes the employee's replies receives only the conversation and the context for its role. Earlier hints reappear when the chat history is loaded within the same session.

In PRACTICE, the same hint generator analyzes the trainee’s latest message while the avatar plays the client. It uses the case’s current hint prompt as a reference for sales techniques. When it recognizes a move, it displays a card under the trainee’s message and restores it with the session history.

---

### Current state

| Component | State |
|---|---|
| Domain (states, events, transitions, context) | ✅ ready |
| Application (FSMService, SessionRunner, commands, effects, ports) | ✅ ready |
| Sessions | In memory (`InMemorySessionStore`) |
| Prompt storage | PostgreSQL in production, JSON by default for local development ([migration](docs/PROMPT_MIGRATION.md)) |
| LLM | GigaChat adapters for dialogue, evaluation, training, and EXAMPLE/PRACTICE hints. Offline stubs support the core dialogue flow |
| TTS | ✅ SaluteSpeech + `NullTTS` (fallback), file-based audio cache |
| STT | ✅ SaluteSpeech (`/api/stt`) + Web Speech API as fallback |
| Case content | ✅ multi-case (`dialogues.md`, `facts.md`, `checklist.json`) + `default/` references |
| Web UI | ✅ welcome + session (avatar, audio player, PDF presentations) |
| Web API | ✅ `/api/sessions/*`, `/api/audio/{key}`, `/api/stt` |
| Admin panel | ✅ prompts, modes, quiz, stage_director, checklists, case files (upload/download/restore) |
| Deployment | ✅ Docker + docker-compose + nginx + certbot (Let's Encrypt) |

---

### Architecture

Layered, with the dependency rule pointing inward:

```
infrastructure ──▶ application ──▶ domain
       │                │
       └── composition (DI/assembly)
```

**Key rules:**

| Layer | Async? | I/O? | May import |
|---|---|---|---|
| `domain/` | no | no | — |
| `application/` | no | no (effects only) | `domain/` |
| `infrastructure/` | yes | yes | `domain/`, `application/` |
| `composition/` | yes | yes | everything |

**FSMService** is a synchronous pure function: `(state, command, ctx) → (new_state, new_ctx, effects)`. No LLM/DB calls from the FSM; side effects are expressed as effects and executed by adapters.

**SessionRunner** is an async coordinator: loads the snapshot, invokes FSMService, executes effects (persist, LLM calls through ports, TTS synthesis, audio cache), and returns the enriched result.

**Ports** (`application/ports/`) include `avatar`, `example_hint`, `answer_checker`, `practice_evaluator`, `stage_director`, `session_store`, `tts_client`, and `stt_client`.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for details.

---

### Stack

| Purpose | Technology |
|---|---|
| Language | Python **3.13** |
| Package manager | Poetry |
| Web | FastAPI + Uvicorn |
| Templates | Jinja2 |
| Validation | Pydantic v2, pydantic-settings |
| HTTP client | httpx |
| Multipart forms | python-multipart |
| LLM | GigaChat (`gigachat`) + stubs |
| TTS / STT | SaluteSpeech REST |
| Session storage | In memory |
| Prompt storage | PostgreSQL 16 with SQLAlchemy and psycopg, or JSON (`var/prompts/`) |
| Database migrations | Alembic |
| Tests | pytest, pytest-asyncio, pytest-cov |
| Quality | ruff (lint+format), mypy strict, pre-commit |
| Deployment | Docker, docker-compose, nginx, certbot |

---

### Quick start

#### Requirements

- Python 3.13
- Poetry ≥ 2.0
- (optional) SaluteSpeech / GigaChat keys — without them the UI runs in text mode on stubs

#### Installation

```bash
git clone <repo-url> ai-tutor
cd ai-tutor
poetry install
poetry run pre-commit install
cp .env.example .env
# edit .env: SaluteSpeech / GigaChat keys (or leave them empty)
```

#### Running the dev server

```bash
poetry run python -m src
```

Or via uvicorn:

```bash
poetry run uvicorn composition.app:create_app --factory --reload --app-dir src
```

It will open at `http://127.0.0.1:8000/`.

---

### Configuration

All settings are read from `.env` (see `.env.example`). The application starts even without `.env`: TTS/STT/LLM degrade to fallbacks.

| Variable | Purpose | Default |
|---|---|---|
| `SALUTESPEECH_API_KEY` | Authorization key (Basic) | empty = TTS/STT off |
| `SALUTESPEECH_SCOPE` | OAuth scope | `SALUTE_SPEECH_PERS` |
| `SALUTESPEECH_VOICE` | Speaker voice | `Bys_24000` |
| `SALUTESPEECH_FORMAT` | Audio format | `wav16` |
| `SALUTESPEECH_CA_BUNDLE` | Path to the Ministry of Digital Development root CA | `russian_trusted_root_ca.cer` |
| `SALUTESPEECH_ENABLED` | Global TTS toggle | `true` |
| `TTS_CACHE_DIR` | File-based audio cache directory | `var/tts` |
| `PROMPTS_BACKEND` | Prompt storage backend (`file` or `postgres`) | `file` |
| `PROMPTS_PATH` | Prompt JSON path in file mode | `var/prompts/templates.json` |
| `DATABASE_URL` | PostgreSQL connection URL | In Compose, derived from `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` when empty |

> GigaChat keys and admin access — see `.env.example` and `infrastructure/config.py` / `infrastructure/web/security.py`.

If an integration uses the Russian Trusted Root CA, place `russian_trusted_root_ca.cer` in the project root. The Docker build includes it when the file is present.

---

### Repository structure

```
src/
├── domain/                  # FSM core: states, events, transitions, context, types
├── application/             # FSMService, SessionRunner, commands, effects
│   └── ports/               # Protocol interfaces for adapters
├── infrastructure/
│   ├── config.py            # settings (pydantic-settings)
│   ├── content/             # cases and checklists
│   │   ├── registry.py      # registry of available cases
│   │   ├── case_loader.py   # read/write/restore case files
│   │   └── cases/<case>/    # dialogues.md, facts.md, checklist.json (+ default/)
│   ├── llm/                 # gigachat_* adapters + stub_* + prompt_store + content_render
│   ├── tts/                 # salute_speech, null_tts, audio_cache, cache_cleaner
│   ├── stt/                 # salute_speech, null_stt
│   ├── persistence/         # in-memory sessions, PostgreSQL prompts, migration CLI
│   └── web/                 # FastAPI routes, templates, static
│       ├── routes_api.py    # /api/*
│       ├── routes_ui.py     # / (welcome, session)
│       ├── routes_admin.py  # /admin/*
│       ├── command_mapper.py, schemas.py, serializers.py, security.py
│       ├── templates/       # welcome.html, session.html, admin_prompts.html
│       └── static/          # app.js, welcome.js, styles.css, admin.css, fonts, PDF presentations
└── composition/             # application assembly (DI)

tests/
├── unit/                    # domain, application, infrastructure (llm/tts/web/content)
├── integration/web/         # web API via httpx.AsyncClient
└── fakes/                   # test doubles

deploy/                      # nginx, certbot, scripts (deploy.sh, init-letsencrypt.sh)
alembic/                     # PostgreSQL schema migrations
docs/                        # ARCHITECTURE, SCOPE, ROADMAP, FSM_*, DEPLOY, DECISIONS, adr/
scripts/                     # dump.sh
var/
├── prompts/templates.json   # file-based prompt storage
└── tts/                     # synthesized audio cache (gitignore)
Dockerfile, docker-compose.yml
```

---

### Cases and content

Case templates included in the repository (`src/infrastructure/content/cases/`):

| case_id | Purpose |
|---|---|
| `cc_novichok` | Credit card, newcomer (basic) |
| `aida` | AIDA methodology |
| `pusk` | PUSK methodology |
| `spin` | SPIN methodology |
| `storytelling` | Storytelling |
| `xpv` | XPV methodology |

Each case contains three editable files:

- `dialogues.md` — example dialogues;
- `facts.md` — facts about the product/methodology;
- `checklist.json` — practice evaluation checklist by zones (`needs`, `pitch`, `conditions`).

Reference versions are stored under `<case>/default/` and are used for restoration through the admin panel. Read/write/cache invalidation — `infrastructure/content/case_loader.py`; case registry — `registry.py`.

---

### Admin panel

Access is protected by `require_admin` (`infrastructure/web/security.py`). Template — `admin_prompts.html`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/admin/prompts` | Editor for prompts/modes/quiz/checklists (case selection via query `case_id`) |
| `POST` | `/admin/prompts` | Save system prompt, state templates, mode prompts, quiz, stage_director |
| `GET` | `/admin/case/{case_id}/{file_key}` | Download case file (`dialogues`/`facts`/`checklist`) |
| `POST` | `/admin/case/{case_id}/{file_key}` | Upload case file (UTF-8, ≤ 1 MB) |
| `POST` | `/admin/case/{case_id}/{file_key}/restore` | Restore file from `default/` |
| `POST` | `/admin/case/{case_id}/checklist/edit` | Save/add/remove checklist items |
| `POST` | `/admin/prompts/{case_id}/mode/{mode_key}/restore` | Restore default mode prompt |
| `POST` | `/admin/prompts/{case_id}/quiz/restore` | Restore default quiz prompt |

The admin editor saves global and per-case prompts to the configured `PromptStore` backend. PostgreSQL stores the documents in the `prompt_documents` table as JSONB. Case materials such as dialogues, facts, and checklists are editable files. See [prompt migration and rollback](docs/PROMPT_MIGRATION.md).

---

### HTTP API

Prefix — `/api`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/sessions` | Create a session, get the avatar's first reply |
| `GET` | `/api/sessions/{id}` | Get the current session state |
| `POST` | `/api/sessions/{id}/commands` | Send a command to the FSM |
| `GET` | `/api/audio/{key}` | Get cached TTS audio |
| `POST` | `/api/stt` | Recognize speech (SaluteSpeech) |
| `GET` | `/` | Simulator UI (welcome) |

**Command format:**

```json
{ "command": { "type": "SelectMode", "mode": "training" } }
```

Mapping of API command types to `application.commands.*` — in `infrastructure/web/command_mapper.py`.

Session responses include `example_hints` and `practice_hints`. The `message_index` links each hint to its message in `history`. Each hint has a `technique`, `move`, and `text`.

---

### FSM: domain model

#### States

`INIT`, `RESUME_PROMPT`, `MENU`, `WELCOME`, `SKIP_WARNING_1/2`, `TRAINING`, `TRAINING_QUIZ`, `TRAINING_EXPLAIN`, `TRAINING_DONE`, `EXAMPLE`, `EXAMPLE_DONE`, `PRACTICE`, `PRACTICE_EVAL`, `PRACTICE_PARTIAL`, `PRACTICE_SUCCESS`, `KNOWLEDGE`, `KNOWLEDGE_DONE`, `FINISH`.

#### Principles

1. **Pure transition table.** `(state, event) → state` without reading the context (`domain/transitions.py`).
2. **Guards live in FSMService.** The context only influences event selection, not the transition outcome.
3. **LLM verdict as a fact.** Commands carry the ready-made decision (`SubmitQuizAnswer(correct=bool)`, `PracticeEvaluated(weak_zones=...)`) rather than raw text. See [ADR-004](docs/adr/ADR-004-llm-verdict-as-fact.md).
4. **Dynamic transition as a special case.** `RESUME_CONFIRMED` → `ctx.saved_state`; it is not part of the table and is handled explicitly.
5. **No remediation loop limits.** `cycle_count` is an observer, not a controller. See [ADR-005](docs/adr/ADR-005-no-cycle-limits.md).

The full Mermaid diagram and transition table — in [`docs/FSM_DESIGN.md`](docs/FSM_DESIGN.md).

---

### Development

#### Lint and format

```bash
poetry run ruff check .
poetry run ruff format .
```

#### Types

```bash
poetry run mypy
```

Strict mode (`strict = true`); tests are softer (see `[[tool.mypy.overrides]]` in `pyproject.toml`).

#### Pre-commit

```bash
poetry run pre-commit run --all-files
```

#### Code conventions

- Lines up to 100 characters.
- Double quotes.
- Imports sorted by ruff (`I`-rules).
- All public functions/classes have docstrings and type hints.
- In `domain/` and `application/` — no `async`, no external imports beyond the standard library and domain.

---

### Testing

```bash
poetry run pytest                       # all tests
poetry run pytest tests/unit            # unit only
poetry run pytest tests/integration     # integration only
poetry run pytest --cov=src --cov-report=term-missing
```

Test structure:

- `tests/unit/domain/` — states, events, transitions, context;
- `tests/unit/application/` — FSMService (by command groups), SessionRunner;
- `tests/unit/infrastructure/` — llm (avatar, checker, prompt_store, content_render), tts (cache, cleaner, null), web (routes_admin, schemas), content (cases, checklists);
- `tests/integration/web/` — web API via `httpx.AsyncClient`.

Set `AI_TUTOR_TEST_POSTGRES_URL` to a test database URL to enable the PostgreSQL prompt migration integration test. The test creates a temporary schema.

Markers:

| Marker | Purpose |
|---|---|
| `unit` | Fast, no I/O |
| `integration` | Web API via `httpx.AsyncClient` |

---

### Deployment

The production app runs on Docker Compose with PostgreSQL 16, nginx, and Certbot. For VPS setup and TLS, see [Deployment to a VPS](docs/DEPLOY.md).

#### Updating an existing deployment

1. Fetch the release from `main` and check its commit. Tag the image used by the running app for rollback, then build the replacement while the service is still running.
2. Back up `.env` and the prompt store. Use `pg_dump` for PostgreSQL. In file mode, stop the app before copying the prompt JSON to capture the latest edits. With the app stopped, copy its editable case files and product registry before replacing the container.
3. Apply the Alembic migrations if the release changes the PostgreSQL schema. For the initial switch from JSON to PostgreSQL, import the JSON and verify that the stored documents match before enabling `PROMPTS_BACKEND=postgres`. [Prompt migration and rollback](docs/PROMPT_MIGRATION.md)
4. Recreate the `app` container and restore the case files before starting it. Reload nginx and check the app over HTTPS and the prompts in the admin panel.

Recreating the container clears active training sessions because the session store runs in memory.

---

### Documentation

| Document | Contents |
|---|---|
| [`docs/SCOPE.md`](docs/SCOPE.md) | What is and is **not** in the MVP |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Layers, dependency rules, control flow |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Slices 1–9 |
| [`docs/FSM_DESIGN.md`](docs/FSM_DESIGN.md) | Full map of states, events, transitions, Mermaid |
| [`docs/FSM_INVARIANTS.md`](docs/FSM_INVARIANTS.md) | Which event changes which context fields |
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Deployment to a VPS (Docker, nginx, TLS) |
| [`docs/PROMPT_MIGRATION.md`](docs/PROMPT_MIGRATION.md) | Import, verify, and export prompt documents |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Architectural decisions log |
| `docs/adr/ADR-004…012` | Specific accepted decisions |

---

### Roadmap

| Slice | Purpose | Status |
|---|---|---|
| 1 | In-memory FSM core | ✅ |
| 2 | PostgreSQL prompt storage and Alembic | ✅ Prompts in production. Session persistence remains planned |
| 3 | LLM stub with effects | ✅ |
| 4 | Minimal HTTP API | ✅ |
| 5 | Simulator UI | ✅ |
| 6 | Real GigaChat | ✅ |
| 7 | Voice (TTS + STT) | ✅ |
| 8 | Prompts and cases admin | ✅ |
| 9 | Deployment to a VPS | ✅ |

---

### License

Released under the [MIT License](LICENSE).

You are free to use, modify, and distribute this code, including for commercial purposes, provided that the license text and copyright notice are preserved.

[⬆ Back to top](#ai-tutor)

---

<a id="-русская-версия"></a>

## 🇷🇺 Русская версия

### Содержание

- [Что это](#что-это)
- [Подсказки в режимах «Пример» и «Практика»](#подсказки-в-режимах-пример-и-практика)
- [Текущее состояние](#текущее-состояние)
- [Архитектура](#архитектура)
- [Стек](#стек)
- [Быстрый старт](#быстрый-старт)
- [Конфигурация](#конфигурация)
- [Структура репозитория](#структура-репозитория)
- [Кейсы и контент](#кейсы-и-контент)
- [Админка](#админка)
- [HTTP API](#http-api-1)
- [FSM: модель домена](#fsm-модель-домена)
- [Разработка](#разработка)
- [Тестирование](#тестирование)
- [Деплой](#деплой)
- [Документация](#документация)
- [Дорожная карта](#дорожная-карта)
- [Лицензия](#лицензия)

---

### Что это

AI-наставник для обучения клиентских менеджеров банка продажам банковских продуктов в формате интерактивного тренажёра.

Сотрудник банка тренируется продавать банковский продукт в режимах:

| Режим | Кто играет роль AI | Кто играет роль пользователя |
|---|---|---|
| **Обучение** (TRAINING) | Преподаватель | Ученик (отвечает на квиз) |
| **Пример** (EXAMPLE) | Сотрудник банка | Клиент |
| **Практика** (PRACTICE) | Клиент | Сотрудник банка (оценивается LLM) |
| **Знание** (KNOWLEDGE) | Преподаватель западающих зон | Ученик |

При неуспешной Практике запускается петля **Пример → Практика → Знание** до успеха. Подробнее — [`docs/SCOPE.md`](docs/SCOPE.md).

Тренажёр поддерживает несколько кейсов (продуктов/методик продаж) — см. [Кейсы и контент](#кейсы-и-контент).

#### Подсказки в режимах «Пример» и «Практика»

В реплике AI-сотрудника может появиться сворачиваемая карточка с лампочкой. В заголовке указан приём, внутри — объяснение, зачем его применили в этой реплике. При наведении на карточку или фокусе на её заголовке название техники продаж сразу появляется рядом с репликой или под ней.

Отдельный клиент GigaChat получает ход разговора, факты кейса и предыдущие подсказки этого диалога. Клиент GigaChat, который пишет реплики сотрудника, получает только диалог и контекст своей роли. При повторной загрузке чата в той же сессии подсказки восстанавливаются вместе с репликами.

В «Практике» тот же подсказчик разбирает последнюю реплику стажёра, пока аватар играет клиента. Справочник техник он берёт из действующего промпта разбора реплик для этого кейса. Если подсказчик распознал приём, карточка появляется под сообщением стажёра и восстанавливается вместе с историей сессии.

---

### Текущее состояние

| Компонент | Состояние |
|---|---|
| Domain (states, events, transitions, context) | ✅ готов |
| Application (FSMService, SessionRunner, commands, effects, ports) | ✅ готов |
| Сессии | В памяти (`InMemorySessionStore`) |
| Хранилище промптов | PostgreSQL на рабочем сервере, JSON по умолчанию для локальной разработки ([перенос](docs/PROMPT_MIGRATION.md)) |
| LLM | GigaChat для диалога, оценки, обучения и подсказок EXAMPLE/PRACTICE. Стабы для основных режимов без GigaChat |
| TTS | ✅ SaluteSpeech + `NullTTS` (фолбэк), файловый кэш аудио |
| STT | ✅ SaluteSpeech (`/api/stt`) + Web Speech API как fallback |
| Контент кейсов | ✅ multi-case (`dialogues.md`, `facts.md`, `checklist.json`) + эталоны `default/` |
| Web UI | ✅ welcome + session (аватар, аудиоплеер, презентации PDF) |
| Web API | ✅ `/api/sessions/*`, `/api/audio/{key}`, `/api/stt` |
| Админка | ✅ промпты, режимы, квиз, stage_director, чек-листы, файлы кейса (upload/download/restore) |
| Деплой | ✅ Docker + docker-compose + nginx + certbot (Let's Encrypt) |

---

### Архитектура

Слоистая, dependency rule направлен внутрь:

```
infrastructure ──▶ application ──▶ domain
       │                │
       └── composition (DI/сборка)
```

**Ключевые правила:**

| Слой | Async? | I/O? | Может импортировать |
|---|---|---|---|
| `domain/` | нет | нет | — |
| `application/` | нет | нет (только эффекты) | `domain/` |
| `infrastructure/` | да | да | `domain/`, `application/` |
| `composition/` | да | да | всё |

**FSMService** — синхронная чистая функция: `(state, command, ctx) → (new_state, new_ctx, effects)`. Никаких вызовов LLM/БД из FSM, побочные действия выражаются эффектами и исполняются адаптерами.

**SessionRunner** — async-координатор: загружает снапшот, вызывает FSMService, исполняет эффекты (persist, LLM-вызовы через порты, TTS-синтез, кэш аудио), возвращает обогащённый результат.

В `application/ports/` определены порты `avatar`, `example_hint`, `answer_checker`, `practice_evaluator`, `stage_director`, `session_store`, `tts_client` и `stt_client`.

Подробнее — [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

### Стек

| Назначение | Технология |
|---|---|
| Язык | Python **3.13** |
| Менеджер пакетов | Poetry |
| Web | FastAPI + Uvicorn |
| Шаблоны | Jinja2 |
| Валидация | Pydantic v2, pydantic-settings |
| HTTP-клиент | httpx |
| Формы (multipart) | python-multipart |
| LLM | GigaChat (`gigachat`) + стабы |
| TTS / STT | SaluteSpeech REST |
| Хранилище сессий | В памяти |
| Хранилище промптов | PostgreSQL 16 через SQLAlchemy и psycopg или JSON (`var/prompts/`) |
| Миграции БД | Alembic |
| Тесты | pytest, pytest-asyncio, pytest-cov |
| Качество | ruff (lint+format), mypy strict, pre-commit |
| Деплой | Docker, docker-compose, nginx, certbot |

---

### Быстрый старт

#### Требования

- Python 3.13
- Poetry ≥ 2.0
- (опционально) ключи SaluteSpeech / GigaChat — без них UI работает в текстовом режиме на стабах

#### Установка

```bash
git clone <repo-url> ai-tutor
cd ai-tutor
poetry install
poetry run pre-commit install
cp .env.example .env
# отредактируй .env: ключи SaluteSpeech / GigaChat (или оставь пустыми)
```

#### Запуск dev-сервера

```bash
poetry run python -m src
```

Или через uvicorn:

```bash
poetry run uvicorn composition.app:create_app --factory --reload --app-dir src
```

Откроется на `http://127.0.0.1:8000/`.

---

### Конфигурация

Все настройки — через `.env` (см. `.env.example`). Приложение запускается даже без `.env`: TTS/STT/LLM деградируют к фолбэкам.

| Переменная | Назначение | Дефолт |
|---|---|---|
| `SALUTESPEECH_API_KEY` | Ключ авторизации (Basic) | пусто = TTS/STT off |
| `SALUTESPEECH_SCOPE` | OAuth scope | `SALUTE_SPEECH_PERS` |
| `SALUTESPEECH_VOICE` | Голос диктора | `Bys_24000` |
| `SALUTESPEECH_FORMAT` | Формат аудио | `wav16` |
| `SALUTESPEECH_CA_BUNDLE` | Путь к корневому CA Минцифры | `russian_trusted_root_ca.cer` |
| `SALUTESPEECH_ENABLED` | Глобальный выключатель TTS | `true` |
| `TTS_CACHE_DIR` | Директория файлового кэша аудио | `var/tts` |
| `PROMPTS_BACKEND` | Хранилище промптов (`file` или `postgres`) | `file` |
| `PROMPTS_PATH` | Путь к JSON в файловом режиме | `var/prompts/templates.json` |
| `DATABASE_URL` | URL подключения к PostgreSQL | Если пуст, Compose собирает URL из `POSTGRES_USER`, `POSTGRES_PASSWORD` и `POSTGRES_DB` |

> GigaChat-ключи и admin-доступ см. в `.env.example` и `infrastructure/config.py` / `infrastructure/web/security.py`.

Если интеграция использует «Russian Trusted Root CA», положи `russian_trusted_root_ca.cer` в корень проекта. Docker добавит сертификат в образ при сборке, если файл есть.

---

### Структура репозитория

```
src/
├── domain/                  # FSM-ядро: states, events, transitions, context, types
├── application/             # FSMService, SessionRunner, commands, effects
│   └── ports/               # Protocol-интерфейсы адаптеров
├── infrastructure/
│   ├── config.py            # настройки (pydantic-settings)
│   ├── content/             # кейсы и чек-листы
│   │   ├── registry.py      # реестр доступных кейсов
│   │   ├── case_loader.py   # чтение/запись/restore файлов кейса
│   │   └── cases/<case>/    # dialogues.md, facts.md, checklist.json (+ default/)
│   ├── llm/                 # gigachat_* адаптеры + stub_* + prompt_store + content_render
│   ├── tts/                 # salute_speech, null_tts, audio_cache, cache_cleaner
│   ├── stt/                 # salute_speech, null_stt
│   ├── persistence/         # сессии в памяти, промпты в PostgreSQL, CLI для переноса
│   └── web/                 # FastAPI-роуты, шаблоны, статика
│       ├── routes_api.py    # /api/*
│       ├── routes_ui.py     # / (welcome, session)
│       ├── routes_admin.py  # /admin/*
│       ├── command_mapper.py, schemas.py, serializers.py, security.py
│       ├── templates/       # welcome.html, session.html, admin_prompts.html
│       └── static/          # app.js, welcome.js, styles.css, admin.css, шрифты, PDF-презентации
└── composition/             # сборка приложения (DI)

tests/
├── unit/                    # domain, application, infrastructure (llm/tts/web/content)
├── integration/web/         # web API через httpx.AsyncClient
└── fakes/                   # тестовые двойники

deploy/                      # nginx, certbot, scripts (deploy.sh, init-letsencrypt.sh)
alembic/                     # миграции схемы PostgreSQL
docs/                        # ARCHITECTURE, SCOPE, ROADMAP, FSM_*, DEPLOY, DECISIONS, adr/
scripts/                     # dump.sh
var/
├── prompts/templates.json   # файловое хранилище промптов
└── tts/                     # кэш синтезированного аудио (gitignore)
Dockerfile, docker-compose.yml
```

---

### Кейсы и контент

Шаблоны кейсов в репозитории (`src/infrastructure/content/cases/`):

| case_id | Назначение |
|---|---|
| `cc_novichok` | Кредитная карта, новичок (базовый) |
| `aida` | Методика AIDA |
| `pusk` | Методика ПУСК |
| `spin` | Методика SPIN |
| `storytelling` | Сторителлинг |
| `xpv` | Методика ХПВ |

Каждый кейс содержит три редактируемых файла:

- `dialogues.md` — примеры диалогов;
- `facts.md` — факты о продукте/методике;
- `checklist.json` — чек-лист оценки практики по зонам (`needs`, `pitch`, `conditions`).

Эталонные версии хранятся в `<case>/default/` и используются для восстановления через админку. Чтение/запись/инвалидация кэша — `infrastructure/content/case_loader.py`; реестр кейсов — `registry.py`.

---

### Админка

Доступ — через `require_admin` (`infrastructure/web/security.py`). Шаблон — `admin_prompts.html`.

| Метод | Путь | Назначение |
|---|---|---|
| `GET` | `/admin/prompts` | Редактор промптов/режимов/квиза/чек-листов (выбор кейса через query `case_id`) |
| `POST` | `/admin/prompts` | Сохранить system-промпт, шаблоны состояний, промпты режимов, квиз, stage_director |
| `GET` | `/admin/case/{case_id}/{file_key}` | Скачать файл кейса (`dialogues`/`facts`/`checklist`) |
| `POST` | `/admin/case/{case_id}/{file_key}` | Загрузить файл кейса (UTF-8, ≤ 1 МБ) |
| `POST` | `/admin/case/{case_id}/{file_key}/restore` | Восстановить файл из `default/` |
| `POST` | `/admin/case/{case_id}/checklist/edit` | Сохранить/добавить/удалить элементы чек-листа |
| `POST` | `/admin/prompts/{case_id}/mode/{mode_key}/restore` | Восстановить промпт режима по умолчанию |
| `POST` | `/admin/prompts/{case_id}/quiz/restore` | Восстановить промпт квиза по умолчанию |

Админка сохраняет общие промпты и промпты отдельных кейсов через `PromptStore`. В PostgreSQL эти документы хранятся в таблице `prompt_documents` в формате JSONB. Диалоги, факты и чек-листы кейсов редактируются как файлы. См. [перенос промптов и возврат к JSON](docs/PROMPT_MIGRATION.md).

---

### HTTP API

Префикс — `/api`.

| Метод | Путь | Назначение |
|---|---|---|
| `POST` | `/api/sessions` | Создать сессию, получить первую реплику аватара |
| `GET` | `/api/sessions/{id}` | Получить текущее состояние сессии |
| `POST` | `/api/sessions/{id}/commands` | Отправить команду в FSM |
| `GET` | `/api/audio/{key}` | Получить кэшированное TTS-аудио |
| `POST` | `/api/stt` | Распознать речь (SaluteSpeech) |
| `GET` | `/` | UI тренажёра (welcome) |

**Формат команды:**

```json
{ "command": { "type": "SelectMode", "mode": "training" } }
```

Маппинг типов команд из API в `application.commands.*` — в `infrastructure/web/command_mapper.py`.

Ответ сессии содержит `example_hints` и `practice_hints`. Поле `message_index` связывает подсказку с репликой в `history`, а поля `technique`, `move` и `text` содержат технику, приём и пояснение.

---

### FSM: модель домена

#### Состояния

`INIT`, `RESUME_PROMPT`, `MENU`, `WELCOME`, `SKIP_WARNING_1/2`, `TRAINING`, `TRAINING_QUIZ`, `TRAINING_EXPLAIN`, `TRAINING_DONE`, `EXAMPLE`, `EXAMPLE_DONE`, `PRACTICE`, `PRACTICE_EVAL`, `PRACTICE_PARTIAL`, `PRACTICE_SUCCESS`, `KNOWLEDGE`, `KNOWLEDGE_DONE`, `FINISH`.

#### Принципы

1. **Чистая таблица переходов.** `(state, event) → state` без чтения контекста (`domain/transitions.py`).
2. **Guards в FSMService.** Контекст влияет только на выбор события, не на исход перехода.
3. **LLM-вердикт как факт.** Команды несут готовое решение (`SubmitQuizAnswer(correct=bool)`, `PracticeEvaluated(weak_zones=...)`), а не сырой текст. См. [ADR-004](docs/adr/ADR-004-llm-verdict-as-fact.md).
4. **Динамический переход — спецслучай.** `RESUME_CONFIRMED` → `ctx.saved_state`; в таблицу не входит, обрабатывается явно.
5. **Без лимитов петли ремедиации.** `cycle_count` — наблюдатель, не контроллер. См. [ADR-005](docs/adr/ADR-005-no-cycle-limits.md).

Полная Mermaid-диаграмма и таблица переходов — в [`docs/FSM_DESIGN.md`](docs/FSM_DESIGN.md).

---

### Разработка

#### Линтер и формат

```bash
poetry run ruff check .
poetry run ruff format .
```

#### Типы

```bash
poetry run mypy
```

Строгий режим (`strict = true`); тесты — мягче (см. `[[tool.mypy.overrides]]` в `pyproject.toml`).

#### Pre-commit

```bash
poetry run pre-commit run --all-files
```

#### Соглашения по коду

- Строки до 100 символов.
- Кавычки — двойные.
- Импорты сортирует ruff (`I`-rules).
- Все публичные функции/классы — с docstring и type hints.
- В `domain/` и `application/` — никаких `async`, никаких внешних импортов кроме стандартной библиотеки и domain.

---

### Тестирование

```bash
poetry run pytest                       # все тесты
poetry run pytest tests/unit            # только юнит
poetry run pytest tests/integration     # только интеграционные
poetry run pytest --cov=src --cov-report=term-missing
```

Структура тестов:

- `tests/unit/domain/` — состояния, события, переходы, контекст;
- `tests/unit/application/` — FSMService (по группам команд), SessionRunner;
- `tests/unit/infrastructure/` — llm (avatar, checker, prompt_store, content_render), tts (cache, cleaner, null), web (routes_admin, схемы), content (кейсы, чек-листы);
- `tests/integration/web/` — web API через `httpx.AsyncClient`.

Для интеграционного теста переноса промптов укажи URL тестовой БД в `AI_TUTOR_TEST_POSTGRES_URL`. Тест создаёт временную схему.

Маркеры:

| Маркер | Назначение |
|---|---|
| `unit` | Быстрые, без I/O |
| `integration` | Web API через `httpx.AsyncClient` |

---

### Деплой

Рабочий сервис запущен через Docker Compose с PostgreSQL 16, nginx и Certbot. Подготовка VPS и настройка TLS описаны в [инструкции по развёртыванию](docs/DEPLOY.md).

#### Обновление развёрнутого сервиса

1. Получи релиз из `main` и проверь коммит. Сохрани тег образа запущенного приложения для отката и собери новый образ, пока сайт работает.
2. Сделай резервную копию `.env` и хранилища промптов. Для PostgreSQL используй `pg_dump`. В файловом режиме скопируй JSON после остановки приложения, чтобы сохранить последние правки. Из остановленного контейнера скопируй редактируемые материалы кейсов и реестр продуктов.
3. Примени миграции Alembic, если релиз меняет схему PostgreSQL. При первом переходе с JSON импортируй файл и сверь содержимое БД с оригиналом перед включением `PROMPTS_BACKEND=postgres`. [Перенос промптов и возврат к JSON](docs/PROMPT_MIGRATION.md)
4. Пересоздай контейнер `app` и верни материалы кейсов до его запуска. Перезагрузи nginx и проверь сайт по HTTPS и промпты в админке.

Пересоздание контейнера сбрасывает активные учебные сессии, поскольку они хранятся в памяти.

---

### Документация

| Документ | Содержание |
|---|---|
| [`docs/SCOPE.md`](docs/SCOPE.md) | Что входит и что **не** входит в MVP |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Слои, правила зависимостей, поток управления |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Срезы 1–9 |
| [`docs/FSM_DESIGN.md`](docs/FSM_DESIGN.md) | Полная карта состояний, событий, переходов, Mermaid |
| [`docs/FSM_INVARIANTS.md`](docs/FSM_INVARIANTS.md) | Какое событие какие поля контекста меняет |
| [`docs/DEPLOY.md`](docs/DEPLOY.md) | Деплой на VPS (Docker, nginx, TLS) |
| [`docs/PROMPT_MIGRATION.md`](docs/PROMPT_MIGRATION.md) | Импорт, сверка и экспорт документов с промптами |
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Архитектурные решения (журнал) |
| `docs/adr/ADR-004…012` | Конкретные принятые решения |

---

### Дорожная карта

| Срез | Назначение | Статус |
|---|---|---|
| 1 | FSM-ядро в памяти | ✅ |
| 2 | PostgreSQL и Alembic | ✅ Хранилище промптов в работе. Постоянное хранилище сессий запланировано |
| 3 | Заглушка LLM с эффектами | ✅ |
| 4 | Минимальный HTTP API | ✅ |
| 5 | UI тренажёра | ✅ |
| 6 | Реальный GigaChat | ✅ |
| 7 | Голос (TTS+STT) | ✅ |
| 8 | Админка промптов и кейсов | ✅ |
| 9 | Деплой на VPS | ✅ |

---

### Лицензия

Проект распространяется под лицензией [MIT](LICENSE).

Вы можете свободно использовать, изменять и распространять этот код, в том числе в коммерческих целях, при условии сохранения текста лицензии и уведомления об авторских правах.

[⬆ Наверх](#ai-tutor)
