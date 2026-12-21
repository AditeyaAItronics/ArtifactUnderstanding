import json
from collections.abc import Callable
from dataclasses import dataclass, field

from app.analysis.llm import TextGenerator

VALID_ANALYSIS = {
    "summary": "A two-year hosting agreement with a 99.9% uptime commitment.",
    "key_points": ["Net-30 payment", "Service credits up to 15%", "Auto-renews yearly"],
    "tags": ["contract", "sla", "renewal"],
    "doc_type": "contract",
}


@dataclass
class Call:
    instruction: str
    prompt: str


Responder = Callable[[Call], "str | Exception"]


def default_responder(call: Call) -> str:
    if "part of a longer document" in call.instruction:
        return f"Notes for a section of {len(call.prompt)} characters."
    return json.dumps(VALID_ANALYSIS)


@dataclass
class FakeGenerator(TextGenerator):
    responder: Responder = default_responder
    model_name: str = "fake/test-model"
    calls: list[Call] = field(default_factory=list)

    async def generate(self, *, instruction: str, prompt: str) -> str:
        call = Call(instruction, prompt)
        self.calls.append(call)
        result = self.responder(call)
        if isinstance(result, Exception):
            raise result
        return result


def scripted(*results: "str | Exception") -> Responder:
    """Return the given results in order, then keep returning the last one."""
    queue = list(results)

    def respond(call: Call) -> "str | Exception":
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return respond
