"""Compare EXAMPLE prompts in GigaChat using only the bundled fictional cases."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path

from gigachat.models import Chat, Messages, MessagesRole

from composition.app import _try_build_gigachat
from infrastructure.config import get_settings
from infrastructure.llm.default_prompts import (
    DEFAULT_EXAMPLE_HINT_PROMPT,
    EXAMPLE_HINT_RESPONSE_FORMAT,
)
from infrastructure.llm.gigachat_example_hint import _parse_hint


async def evaluate(baseline: str | None, model: str | None = None) -> None:
    fixture_path = Path(__file__).parent / "fixtures" / "example_hint_cases.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    prompts = {"current": DEFAULT_EXAMPLE_HINT_PROMPT}
    if baseline is not None:
        prompts = {"baseline": baseline, **prompts}

    settings = get_settings()
    client = _try_build_gigachat(settings)
    if client is None:
        raise SystemExit("GigaChat is not configured.")

    print(f"Model: {model or settings.gigachat_model}", flush=True)
    async with client:
        for label, instructions in prompts.items():
            passed = 0
            for case in fixture["cases"]:
                context = {
                    "case": case["case"],
                    "facts": fixture["facts"],
                    "dialogue": [{"role": role, "text": text} for role, text in case["dialogue"]],
                    "previous_hints": case.get("previous_hints", []),
                }
                request = Chat(
                    model=model or settings.gigachat_model,
                    messages=[
                        Messages(
                            role=MessagesRole.SYSTEM,
                            content=f"{instructions}\n\n{EXAMPLE_HINT_RESPONSE_FORMAT}",
                        ),
                        Messages(
                            role=MessagesRole.USER, content=json.dumps(context, ensure_ascii=False)
                        ),
                    ],
                )
                response = await client.achat(request)
                raw = response.choices[0].message.content if response.choices else ""
                hint = _parse_hint(raw)
                expected = case["expected"]
                if expected is None:
                    matched = (raw or "").strip() == "null"
                else:
                    matched = (
                        hint is not None
                        and hint.technique.casefold() == expected[0].casefold()
                        and re.search(expected[1], hint.move, re.IGNORECASE) is not None
                    )
                passed += matched
                print(f"{label} {case['id']} {'OK' if matched else 'FAIL'} {raw!r}", flush=True)
            print(f"{label} {passed}/{len(fixture['cases'])}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="A UTF-8 prompt for comparison")
    parser.add_argument("--model", help="GigaChat model ID to compare prompts on")
    args = parser.parse_args()
    asyncio.run(
        evaluate(args.baseline.read_text(encoding="utf-8") if args.baseline else None, args.model)
    )
