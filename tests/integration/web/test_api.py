"""Интеграционные тесты HTTP API."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from composition.app import create_app
from domain.types import ExampleHint, ExampleSalesAssessment
from infrastructure.config import Settings
from infrastructure.llm.prompt_store import PromptStore
from infrastructure.llm.stub_avatar import StubAvatar
from infrastructure.llm.stub_customer_profile import StubCustomerProfileGenerator
from infrastructure.llm.stub_stage_director import StubStageDirector
from infrastructure.persistence.in_memory_session_store import InMemorySessionStore
from infrastructure.tts.null_tts import NullTTS

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def client() -> TestClient:
    app = create_app(store=InMemorySessionStore(), tts=NullTTS())
    return TestClient(app)


@pytest.mark.integration
def test_create_session_returns_menu(client: TestClient) -> None:
    res = client.post("/api/sessions")
    assert res.status_code == 201
    body = res.json()
    assert body["state"] == "MENU"
    assert "session_id" in body
    assert any(c["type"] == "start_training" for c in body["available_commands"])


@pytest.mark.integration
def test_create_session_with_welcome_payload_starts_training(client: TestClient) -> None:
    res = client.post(
        "/api/sessions",
        json={"employee_name": "Анна", "product_id": "cc_novichok"},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["state"] == "WELCOME"
    assert body["ctx"]["employee_name"] == "Анна"
    assert body["ctx"]["product_id"] == "cc_novichok"
    assert any(c["type"] == "select_mode" for c in body["available_commands"])
    assert any(e["type"] == "emit_text" for e in body["effects"])


@pytest.mark.integration
def test_create_session_emits_avatar_text(client: TestClient) -> None:
    """С Avatar в DI первый ответ содержит реплику аватара для MENU."""
    body = client.post("/api/sessions").json()
    text_effects = [e for e in body["effects"] if e["type"] == "emit_text"]
    assert text_effects, "ожидался EmitText от аватара"
    assert text_effects[0]["text"].strip()


@pytest.mark.integration
def test_create_session_no_audio_with_null_tts(client: TestClient) -> None:
    """NullTTS не должен порождать PlayAudio."""
    body = client.post("/api/sessions").json()
    assert not [e for e in body["effects"] if e["type"] == "play_audio"]


@pytest.mark.integration
def test_example_feedback_is_attached_to_the_history_after_reloading() -> None:
    class Generator:
        async def generate(self, *, case_id, dialogue, previous_hints, mode):
            return ExampleHint("SPIN", "Ситуационный вопрос", "Уточняет исходную ситуацию.")

    class Evaluator:
        async def evaluate(self, *, case_id, dialogue):
            return ExampleSalesAssessment(
                "appropriate", "SPIN", "Ситуационный вопрос", "Уместно в начале разговора."
            )

    client = TestClient(
        create_app(
            tts=NullTTS(),
            example_hint_generator=Generator(),
            example_sales_evaluator=Evaluator(),
        )
    )
    response = client.post(
        "/api/sessions",
        json={"product_id": "cc_novichok", "initial_mode": "example"},
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["state"] == "EXAMPLE"
    note = next(effect for effect in payload["effects"] if effect["type"] == "emit_hint")
    assert note == {
        "type": "emit_hint",
        "technique": "SPIN",
        "move": "Ситуационный вопрос",
        "text": "Уточняет исходную ситуацию.",
    }
    assessment = next(e for e in payload["effects"] if e["type"] == "emit_sales_assessment")
    assert assessment == {
        "type": "emit_sales_assessment",
        "verdict": "appropriate",
        "technique": "SPIN",
        "move": "Ситуационный вопрос",
        "text": "Уместно в начале разговора.",
    }

    reloaded = client.get(f"/api/sessions/{payload['session_id']}").json()
    assert reloaded["history"] == payload["history"]
    assert reloaded["example_hints"] == [
        {"message_index": 0, **{key: val for key, val in note.items() if key != "type"}},
    ]
    assert reloaded["example_sales_assessments"] == [
        {"message_index": 0, **{key: val for key, val in assessment.items() if key != "type"}},
    ]
    assert reloaded["history"][0]["role"] == "assistant"


@pytest.mark.integration
def test_default_app_skips_example_evaluator_and_hints_on_practice_user_turns(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = Settings.model_validate({"prompts_path": str(tmp_path / "prompts.json")})
    raw = '{"technique":"SPIN","move":"Проблемный вопрос","text":"Выясняет затруднение."}'
    message = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw))])
    provider = SimpleNamespace(achat=AsyncMock(return_value=message))
    monkeypatch.setattr("composition.app._try_build_gigachat", lambda _settings: provider)
    client = TestClient(
        create_app(
            settings=settings,
            avatar=StubAvatar(PromptStore(settings.prompts_file)),
            tts=NullTTS(),
            stage_director=StubStageDirector(),
            customer_profile_generator=StubCustomerProfileGenerator(),
        )
    )
    example = client.post(
        "/api/sessions", json={"product_id": "spin", "initial_mode": "example"}
    ).json()
    assert example["state"] == "EXAMPLE"
    assert [effect["type"] for effect in example["effects"]].count("emit_hint") == 1
    assert "emit_sales_assessment" not in [effect["type"] for effect in example["effects"]]
    assert not example["example_sales_assessments"]
    assert provider.achat.await_count == 1

    practice = client.post(
        "/api/sessions", json={"product_id": "spin", "initial_mode": "practice"}
    ).json()
    assert practice["state"] == "PRACTICE"
    assert not practice["practice_hints"]
    assert provider.achat.await_count == 1
    url = f"/api/sessions/{practice['session_id']}"
    command = {"command": {"type": "user_message", "text": "Что вас не устраивает в карте?"}}
    turn = client.post(f"{url}/commands", json=command).json()
    assert provider.achat.await_count == 2
    assert turn["state"] == "PRACTICE"
    assert any(effect["type"] == "emit_text" for effect in turn["effects"])
    assert [effect for effect in turn["effects"] if effect["type"] == "emit_hint"] == [
        {
            "type": "emit_hint",
            "message_role": "user",
            "technique": "SPIN",
            "move": "Проблемный вопрос",
            "text": "Выясняет затруднение.",
        }
    ]

    reloaded = client.get(url).json()
    assert reloaded["practice_hints"] == turn["practice_hints"]
    index = reloaded["practice_hints"][0]["message_index"]
    assert reloaded["history"][index] == {
        "role": "user",
        "text": "Что вас не устраивает в карте?",
    }

    provider.achat.side_effect = RuntimeError("provider unavailable")
    next_turn = client.post(f"{url}/commands", json=command).json()
    assert next_turn["practice_hints"] == reloaded["practice_hints"]
    assert any(effect["type"] == "emit_text" for effect in next_turn["effects"])
    assert not any(effect["type"] == "emit_hint" for effect in next_turn["effects"])


@pytest.mark.integration
def test_get_session_404(client: TestClient) -> None:
    res = client.get("/api/sessions/00000000-0000-0000-0000-000000000000")
    assert res.status_code == 404


@pytest.mark.integration
def test_dispatch_unknown_session_404(client: TestClient) -> None:
    res = client.post(
        "/api/sessions/00000000-0000-0000-0000-000000000000/commands",
        json={"command": {"type": "start_training"}},
    )
    assert res.status_code == 404


@pytest.mark.integration
def test_full_training_flow(client: TestClient) -> None:
    sid = client.post("/api/sessions").json()["session_id"]

    res = client.post(
        f"/api/sessions/{sid}/commands",
        json={"command": {"type": "start_training"}},
    )
    assert res.status_code == 200
    assert res.json()["state"] == "WELCOME"

    res = client.post(
        f"/api/sessions/{sid}/commands",
        json={"command": {"type": "select_mode", "mode": "training"}},
    )
    assert res.json()["state"] == "TRAINING"

    res = client.post(
        f"/api/sessions/{sid}/commands",
        json={"command": {"type": "theory_done"}},
    )
    assert res.json()["state"] == "TRAINING_QUIZ"


@pytest.mark.integration
def test_invalid_command_for_state_returns_409(client: TestClient) -> None:
    sid = client.post("/api/sessions").json()["session_id"]
    res = client.post(
        f"/api/sessions/{sid}/commands",
        json={"command": {"type": "theory_done"}},
    )
    assert res.status_code == 409


@pytest.mark.integration
def test_unknown_command_type_returns_422(client: TestClient) -> None:
    sid = client.post("/api/sessions").json()["session_id"]
    res = client.post(
        f"/api/sessions/{sid}/commands",
        json={"command": {"type": "no_such_command"}},
    )
    assert res.status_code == 422


@pytest.mark.integration
def test_index_html_served(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert "AI Tutor" in res.text


@pytest.mark.integration
def test_audio_endpoint_404_on_unknown_key(client: TestClient) -> None:
    res = client.get("/api/audio/deadbeef.wav")
    assert res.status_code == 404
