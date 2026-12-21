"""The real ADK + LiteLLM path, run offline: LiteLLM's mock_response skips the network."""

import litellm
import pytest

from app.analysis.llm import AdkGenerator, ModelError, TransientModelError

MODEL = "groq/openai/gpt-oss-120b"


async def test_returns_model_text() -> None:
    generator = AdkGenerator(MODEL, api_key="test", mock_response="Hello from the model")

    text = await generator.generate(instruction="Say hello.", prompt="hi")

    assert text == "Hello from the model"
    assert generator.model_name == MODEL


async def test_instruction_with_braces_is_not_treated_as_a_template() -> None:
    generator = AdkGenerator(MODEL, api_key="test", mock_response="ok")

    text = await generator.generate(
        instruction='Respond with JSON like {"summary": "...", "tags": []} and {user_id}.',
        prompt="hi",
    )

    assert text == "ok"


async def test_rate_limit_is_transient() -> None:
    error = litellm.RateLimitError(message="slow down", llm_provider="groq", model=MODEL)
    generator = AdkGenerator(MODEL, api_key="test", mock_response=error)

    with pytest.raises(TransientModelError):
        await generator.generate(instruction="x", prompt="y")


async def test_auth_failure_is_permanent() -> None:
    error = litellm.AuthenticationError(message="bad key", llm_provider="groq", model=MODEL)
    generator = AdkGenerator(MODEL, api_key="test", mock_response=error)

    with pytest.raises(ModelError) as raised:
        await generator.generate(instruction="x", prompt="y")
    assert not isinstance(raised.value, TransientModelError)


async def test_empty_response_is_an_error() -> None:
    generator = AdkGenerator(MODEL, api_key="test", mock_response="")

    with pytest.raises(ModelError):
        await generator.generate(instruction="x", prompt="y")
