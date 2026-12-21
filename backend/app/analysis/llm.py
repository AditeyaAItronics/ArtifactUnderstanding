"""Text generation through Google ADK, using Groq via ADK's LiteLLM connector.

Each call runs a fresh single-turn agent with an in-memory session, so ADK stores
nothing: everything user-owned stays in our own RLS-protected tables.
"""

from typing import Any, Protocol

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from litellm import exceptions as litellm_errors

APP_NAME = "artifact_understanding"


class ModelError(Exception):
    """The model call failed in a way retrying won't fix (bad key, bad request, empty reply)."""


class TransientModelError(ModelError):
    """Rate limit, timeout, or provider outage: worth retrying after a pause."""


class TextGenerator(Protocol):
    model_name: str

    async def generate(self, *, instruction: str, prompt: str) -> str: ...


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
        # A function, not a string: ADK fills {placeholders} in string instructions from
        # session state, which would break instructions that show a JSON example.
        def provide_instruction(_context: ReadonlyContext) -> str:
            return instruction

        agent = LlmAgent(
            name="analyst",
            model=self._llm,
            instruction=provide_instruction,
            generate_content_config=self._config,
        )
        sessions = InMemorySessionService()
        runner = Runner(app_name=APP_NAME, agent=agent, session_service=sessions)
        text = ""
        try:
            session = await sessions.create_session(app_name=APP_NAME, user_id="analysis")
            message = types.Content(role="user", parts=[types.Part(text=prompt)])
            async for event in runner.run_async(
                user_id="analysis", session_id=session.id, new_message=message
            ):
                if event.error_code:
                    # ADK catches provider exceptions and reports them as events, with
                    # the exception class name as error_code.
                    error_type = (
                        TransientModelError
                        if event.error_code in _TRANSIENT_ERROR_NAMES
                        else ModelError
                    )
                    raise error_type(f"model error: {event.error_code}")
                if event.is_final_response() and event.content and event.content.parts:
                    text = "".join(
                        part.text or "" for part in event.content.parts if not part.thought
                    )
        except _TRANSIENT_ERRORS as error:
            raise TransientModelError(type(error).__name__) from error
        except ModelError:
            raise
        except Exception as error:  # Provider SDKs raise many types; none are retryable.
            raise ModelError(type(error).__name__) from error
        finally:
            await runner.close()

        if not text.strip():
            raise ModelError("empty response")
        return text
