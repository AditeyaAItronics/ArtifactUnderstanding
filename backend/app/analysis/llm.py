"""Text generation through Google ADK, using Groq via ADK's LiteLLM connector.

Each call runs a fresh single-turn agent with an in-memory session, so ADK stores
nothing: everything user-owned stays in our own RLS-protected tables.
"""

import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.events import Event
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from litellm import exceptions as litellm_errors

APP_NAME = "artifact_understanding"


class ModelError(Exception):
    """The model call failed in a way retrying won't fix (bad key, bad request, empty reply)."""


class TransientModelError(ModelError):
    """Rate limit, timeout, or provider outage: worth retrying after a pause, unless `daily`.

    `retry_after` is the provider's own estimate in seconds, when it gave one. Only these two
    facts are kept from the provider's message; the text itself is never passed on.
    """

    def __init__(
        self, message: str = "", *, retry_after: float | None = None, daily: bool = False
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        self.daily = daily


_DAILY = re.compile(r"per day|\((?:RPD|TPD)\)", re.IGNORECASE)
_RETRY_AFTER = re.compile(r"try again in\s+((?:\d+(?:\.\d+)?[hms])+)", re.IGNORECASE)
_UNIT_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0}


def classify_rate_limit(message: str) -> tuple[bool, float | None]:
    """(is it a daily cap, seconds until the provider says to retry) from a rate-limit message."""
    daily = bool(_DAILY.search(message))
    found = _RETRY_AFTER.search(message)
    if not found:
        return daily, None
    seconds = sum(
        float(amount) * _UNIT_SECONDS[unit]
        for amount, unit in re.findall(r"(\d+(?:\.\d+)?)([hms])", found.group(1).lower())
    )
    return daily, seconds


def transient(name: str, provider_message: str | None) -> TransientModelError:
    daily, retry_after = classify_rate_limit(provider_message or "")
    return TransientModelError(name, retry_after=retry_after, daily=daily)


class TextGenerator(Protocol):
    model_name: str

    async def generate(self, *, instruction: str, prompt: str) -> str: ...


Role = Literal["user", "assistant"]
Turn = tuple[Role, str]
Tool = Callable[..., Awaitable[str]]


class ChatModel(Protocol):
    model_name: str

    async def converse(
        self,
        *,
        instruction: str,
        history: Sequence[Turn],
        message: str,
        tools: Sequence[Tool] = (),
    ) -> str: ...


_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    litellm_errors.RateLimitError,
    litellm_errors.ServiceUnavailableError,
    litellm_errors.APIConnectionError,
    litellm_errors.Timeout,
    litellm_errors.InternalServerError,
)


_TRANSIENT_ERROR_NAMES = frozenset(error.__name__ for error in _TRANSIENT_ERRORS)


class AdkGenerator:
    def __init__(
        self, model: str, *, api_key: str, temperature: float = 0.2, **litellm_options: Any
    ) -> None:
        self.model_name = model
        self._llm = LiteLlm(model=model, api_key=api_key, **litellm_options)
        self._config = types.GenerateContentConfig(temperature=temperature)

    async def generate(self, *, instruction: str, prompt: str) -> str:
        return await self._run("analyst", instruction, (), prompt, ())

    async def converse(
        self,
        *,
        instruction: str,
        history: Sequence[Turn],
        message: str,
        tools: Sequence[Tool] = (),
    ) -> str:
        return await self._run("assistant", instruction, history, message, tools)

    async def _run(
        self,
        name: str,
        instruction: str,
        history: Sequence[Turn],
        message: str,
        tools: Sequence[Tool],
    ) -> str:
        # A function, not a string: ADK fills {placeholders} in string instructions from
        # session state, which would break instructions that show a JSON example.
        def provide_instruction(_context: ReadonlyContext) -> str:
            return instruction

        agent = LlmAgent(
            name=name,
            model=self._llm,
            instruction=provide_instruction,
            generate_content_config=self._config,
            tools=list(tools),
        )
        sessions = InMemorySessionService()
        runner = Runner(app_name=APP_NAME, agent=agent, session_service=sessions)
        text = ""
        try:
            session = await sessions.create_session(app_name=APP_NAME, user_id="caller")
            # Earlier turns are replayed as session events, so the model sees a real
            # conversation. The session lives only for this call.
            for role, content in history:
                await sessions.append_event(
                    session,
                    Event(
                        author="user" if role == "user" else name,
                        invocation_id="history",
                        content=types.Content(
                            role="user" if role == "user" else "model",
                            parts=[types.Part(text=content)],
                        ),
                    ),
                )
            new_message = types.Content(role="user", parts=[types.Part(text=message)])
            async for event in runner.run_async(
                user_id="caller", session_id=session.id, new_message=new_message
            ):
                if event.error_code:
                    # ADK catches provider exceptions and reports them as events, with
                    # the exception class name as error_code.
                    if event.error_code in _TRANSIENT_ERROR_NAMES:
                        raise transient(event.error_code, event.error_message)
                    raise ModelError(f"model error: {event.error_code}")
                if event.is_final_response() and event.content and event.content.parts:
                    text = "".join(
                        part.text or "" for part in event.content.parts if not part.thought
                    )
        except _TRANSIENT_ERRORS as error:
            raise transient(type(error).__name__, str(error)) from error
        except ModelError:
            raise
        except Exception as error:  # Provider SDKs raise many types; none are retryable.
            raise ModelError(type(error).__name__) from error
        finally:
            await runner.close()

        if not text.strip():
            raise ModelError("empty response")
        return text
