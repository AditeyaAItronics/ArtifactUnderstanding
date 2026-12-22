from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from app.analysis.llm import ChatModel, Tool, Turn


@dataclass
class ChatCall:
    instruction: str
    history: list[Turn]
    message: str
    tools: dict[str, Tool]


ChatResponder = Callable[[ChatCall], Awaitable[str]]


async def echo(call: ChatCall) -> str:
    return f"Answer to: {call.message}"


@dataclass
class FakeChatModel(ChatModel):
    responder: ChatResponder = echo
    model_name: str = "fake/chat-model"
    calls: list[ChatCall] = field(default_factory=list)

    async def converse(
        self,
        *,
        instruction: str,
        history: Sequence[Turn],
        message: str,
        tools: Sequence[Tool] = (),
    ) -> str:
        call = ChatCall(instruction, list(history), message, {t.__name__: t for t in tools})
        self.calls.append(call)
        return await self.responder(call)


def raising(error: Exception) -> ChatResponder:
    async def respond(call: ChatCall) -> str:
        raise error

    return respond
