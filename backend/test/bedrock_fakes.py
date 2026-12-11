"""Shared fakes for Bedrock ``Converse`` responses.

Converse returns the answer as a list of content blocks keyed by kind::

    {"output": {"message": {"role": "assistant", "content": [{"text": "..."}]}},
     "stopReason": "end_turn", "usage": {...}}

Both production call sites — ``TopDownSummarizer._call_bedrock`` and
``RepoBusinessContextExtractor._call_bedrock`` — select the answer as the first
block with a ``"text"`` key. That is deliberate: a reasoning model may emit a
``reasoningContent`` block before the answer, and whether it does varies from
call to call.

Building the shape here, once, keeps fixtures from drifting away from the real
wire format. If you find yourself hand-writing an ``{"output": ...}`` literal in
a test, use :func:`converse_response` instead.
"""

from __future__ import annotations

import copy
from typing import Any


def converse_response(
    text: str | None = None,
    *,
    usage: dict[str, int] | None = None,
    reasoning: str | None = None,
    stop_reason: str = "end_turn",
) -> dict[str, Any]:
    """Build a boto3 ``converse`` response.

    Args:
        text: Content for the ``text`` block. Pass ``None`` to build a response
            with no text block at all, which production code must reject.
        usage: Optional token usage, e.g.
            ``{"inputTokens": 1000, "outputTokens": 200}``. Omitted entirely
            when ``None``, matching responses that carry no usage.
        reasoning: When set, prepends a ``reasoningContent`` block ahead of the
            text block, mirroring a reasoning model's response.
        stop_reason: The response's ``stopReason``.

    Returns:
        The response as boto3 returns it.
    """
    content: list[dict[str, Any]] = []
    if reasoning is not None:
        content.append(
            {"reasoningContent": {"reasoningText": {"text": reasoning, "signature": "s"}}}
        )
    if text is not None:
        content.append({"text": text})

    response: dict[str, Any] = {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop_reason,
    }
    if usage is not None:
        response["usage"] = usage
    return response


class FakeBedrockClient:
    """Bedrock client returning one fixed response, counting invocations.

    Takes a raw response *dict* rather than a text string so tests can also send
    deliberately malformed shapes (no text block). Build well-formed responses
    with :func:`converse_response`.
    """

    def __init__(self, response: dict[str, Any]):
        self._response = response
        self.calls = 0

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        return copy.deepcopy(self._response)


class CapturingBedrockClient(FakeBedrockClient):
    """:class:`FakeBedrockClient` that also records the last request.

    Use when the assertion is about what we *sent* (prompt construction, input
    truncation, spotlighting) rather than what we parsed back.
    """

    def __init__(self, response: dict[str, Any]):
        super().__init__(response)
        self.last_request: dict[str, Any] | None = None

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.last_request = kwargs
        return super().converse(**kwargs)

    def sent_request(self) -> dict[str, Any]:
        """Return the keyword arguments of the captured ``converse`` call."""
        if self.last_request is None:
            raise AssertionError("converse was never called")
        return self.last_request

    def sent_message_content(self) -> str:
        """Return the user message text from the captured request."""
        return self.sent_request()["messages"][0]["content"][0]["text"]


class RejectingBedrockClient:
    """Bedrock client whose every call fails with a ``ClientError``.

    Use to drive the error paths, e.g. a ``ValidationException`` for a thinking
    type the model doesn't accept.
    """

    def __init__(self, message: str, code: str = "ValidationException"):
        self.message = message
        self.code = code
        self.calls = 0

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        self.calls += 1
        raise ClientError({"Error": {"Code": self.code, "Message": self.message}}, "Converse")
