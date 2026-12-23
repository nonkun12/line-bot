"""Read-only smoke test for OpenCode using hosted Gemma 4 E2B through LiteRT-LM."""
from __future__ import annotations

from core.opencode_local_model_client import (
    OpenCodeLocalModelError,
    create_opencode_local_model_client_from_env,
)


def main() -> int:
    try:
        client = create_opencode_local_model_client_from_env()
        response = client.chat.completions.create(
            model=client.model,
            messages=[
                {
                    "role": "system",
                    "content": "Reply with exactly OPENCODE_LOCAL_MODEL_OK and no other text.",
                },
                {"role": "user", "content": "Read-only provider smoke test."},
            ],
            temperature=0.0,
            max_completion_tokens=32,
        )
        content = response.choices[0].message.content
        if "OPENCODE_LOCAL_MODEL_OK" not in content:
            print("OPENCODE_LOCAL_MODEL=FAIL reason=unexpected_response")
            return 1
        print(
            "OPENCODE_LOCAL_MODEL=PASS "
            f"provider=litert-local model={client.model} response_chars={len(content)}"
        )
        return 0
    except OpenCodeLocalModelError as exc:
        print(f"OPENCODE_LOCAL_MODEL=BLOCKED reason={exc}")
        return 2
    except Exception as exc:
        print(f"OPENCODE_LOCAL_MODEL=FAIL reason={type(exc).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
