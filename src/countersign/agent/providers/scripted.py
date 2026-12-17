"""A provider that replays fixed responses. It makes tests and CI evals free and repeatable."""

from collections.abc import Iterable

from countersign.agent.types import ModelRequest, ModelResponse


class ScriptExhaustedError(Exception):
    """The loop asked for more responses than the script contains."""


class ScriptedProvider:
    def __init__(self, responses: Iterable[ModelResponse]) -> None:
        self._responses = iter(responses)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        try:
            return next(self._responses)
        except StopIteration:
            raise ScriptExhaustedError from None
