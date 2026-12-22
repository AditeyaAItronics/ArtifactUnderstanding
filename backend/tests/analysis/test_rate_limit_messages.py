"""Telling a daily cap from a per-minute limit, and what each one does to retries and messages."""

import asyncio
import json

import pytest
from litellm import exceptions as litellm_errors

from app.analysis.analyzer import analyze
from app.analysis.llm import AdkGenerator, TransientModelError, classify_rate_limit
from app.analysis.worker import AnalysisWorker
from app.chat.service import ChatBusy, ChatService
from tests.analysis.fakes import VALID_ANALYSIS, FakeGenerator, scripted
from tests.analysis.test_worker import Sessionmaker, make_document, make_user, state
from tests.chat.fakes import ChatCall, FakeChatModel, raising

DAILY = (
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` service tier "
    "`on_demand` on requests per day (RPD): Limit 100, Used 100, Requested 1. "
    "Please try again in 14m24s. Need more tokens? Upgrade to Dev Tier today."
)
PER_MINUTE = (
    "Rate limit reached for model `openai/gpt-oss-20b` in organization `org_x` service tier "
    "`on_demand` on tokens per minute (TPM): Limit 8000, Used 4757, Requested 3904. "
    "Please try again in 4.9575s."
)
MODEL = "groq/openai/gpt-oss-120b"


@pytest.mark.parametrize(
    ("message", "daily", "retry_after"),
    [
        (DAILY, True, 864.0),
        (PER_MINUTE, False, 4.9575),
        ("... on tokens per day (TPD) ... Please try again in 1h2m3.5s.", True, 3723.5),
        ("... on requests per minute (RPM) ... try again in 6s", False, 6.0),
        ("Rate limit reached. Please wait.", False, None),
        ("connection reset", False, None),
        ("", False, None),
    ],
)
def test_classify_rate_limit(message: str, daily: bool, retry_after: float | None) -> None:
    assert classify_rate_limit(message) == (daily, retry_after)


async def test_provider_rate_limit_error_carries_kind_and_wait() -> None:
    error = litellm_errors.RateLimitError(message=DAILY, llm_provider="groq", model=MODEL)
    generator = AdkGenerator(MODEL, api_key="test", mock_response=error)

    with pytest.raises(TransientModelError) as raised:
        await generator.generate(instruction="x", prompt="y")

    assert raised.value.daily is True
    assert raised.value.retry_after == 864.0
    assert "org_x" not in str(raised.value)  # provider text is never passed on


# --- analysis retries --------------------------------------------------------


async def test_daily_cap_is_not_retried() -> None:
    generator = FakeGenerator(responder=scripted(TransientModelError("x", daily=True)))

    with pytest.raises(TransientModelError):
        await analyze("text", ["text"], generator, text_budget=1000, retry_delays=(0.0, 0.0))

    assert len(generator.calls) == 1


async def test_very_long_waits_are_not_retried() -> None:
    generator = FakeGenerator(responder=scripted(TransientModelError("x", retry_after=300)))

    with pytest.raises(TransientModelError):
        await analyze("text", ["text"], generator, text_budget=1000, retry_delays=(0.0, 0.0))

    assert len(generator.calls) == 1


async def test_the_providers_wait_is_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    generator = FakeGenerator(
        responder=scripted(TransientModelError("x", retry_after=6), json.dumps(VALID_ANALYSIS))
    )

    await analyze("text", ["text"], generator, text_budget=1000, retry_delays=(1.0,))

    assert sleeps == [6.5]


def worker(sessionmaker: Sessionmaker, generator: FakeGenerator) -> AnalysisWorker:
    return AnalysisWorker(
        sessionmaker,
        generator,
        concurrency=1,
        text_budget=10_000,
        max_attempts=3,
        retry_delays=(0.0,),
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            TransientModelError("x", daily=True, retry_after=864),
            "The AI service's daily limit has been reached. Try re-analyzing in about 15 minutes.",
        ),
        (
            TransientModelError("x", daily=True),
            "The AI service's daily limit has been reached. Try re-analyzing later.",
        ),
        (
            TransientModelError("x"),
            "The AI service is busy right now. Try re-analyzing in a few minutes.",
        ),
    ],
)
async def test_failed_analysis_says_why(
    sessionmaker: Sessionmaker, error: Exception, expected: str
) -> None:
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id)

    await worker(sessionmaker, FakeGenerator(responder=scripted(error))).process(
        user_id, document_id
    )

    result = await state(sessionmaker, user_id, document_id)
    assert (result.status, result.error) == ("failed", expected)


# --- chat --------------------------------------------------------------------


async def ask_with(
    sessionmaker: Sessionmaker, error: Exception, monkeypatch: pytest.MonkeyPatch
) -> tuple[ChatBusy, FakeChatModel, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id, "A short contract.", status="ready")
    model = FakeChatModel(responder=raising(error))
    chat = ChatService(
        sessionmaker, model, text_budget=10_000, history_limit=20, retry_delays=(3.0, 8.0)
    )
    with pytest.raises(ChatBusy) as raised:
        await chat.ask(user_id, document_id, "Hi")
    return raised.value, model, sleeps


async def test_chat_daily_cap_is_reported_without_retrying(
    sessionmaker: Sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, model, sleeps = await ask_with(
        sessionmaker, TransientModelError("x", daily=True, retry_after=864), monkeypatch
    )

    assert busy.message == (
        "The AI service's daily limit has been reached. Try again in about 15 minutes."
    )
    assert len(model.calls) == 1 and sleeps == []


async def test_chat_waits_out_a_short_limit_then_succeeds(
    sessionmaker: Sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    user_id = await make_user(sessionmaker)
    document_id = await make_document(sessionmaker, user_id, "A short contract.", status="ready")
    attempts = 0

    async def flaky(call: ChatCall) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TransientModelError("x", retry_after=6)
        return "Fine."

    chat = ChatService(
        sessionmaker,
        FakeChatModel(responder=flaky),
        text_budget=10_000,
        history_limit=20,
        retry_delays=(3.0, 8.0),
    )

    exchange = await chat.ask(user_id, document_id, "Hi")

    assert exchange.answer.content == "Fine."
    assert sleeps == [6.5]


async def test_chat_does_not_make_the_user_wait_long(
    sessionmaker: Sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, model, sleeps = await ask_with(
        sessionmaker, TransientModelError("x", retry_after=30), monkeypatch
    )

    assert busy.message == "The AI service is busy. Try again in 30 seconds."
    assert len(model.calls) == 1 and sleeps == []


async def test_chat_keeps_the_default_message_when_no_wait_is_known(
    sessionmaker: Sessionmaker, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, model, sleeps = await ask_with(sessionmaker, TransientModelError("x"), monkeypatch)

    assert busy.message == "The AI service is busy. Try again in a moment."
    assert len(model.calls) == 3 and sleeps == [3.0, 8.0]
