"""Bedrock throttling is retried with backoff, not counted as a failure."""

import random

import pytest
from botocore.exceptions import ClientError

from src.core.circuit_breaker import CircuitBreaker
from src.vector.throttle import (
    THROTTLE_ERROR_CODES,
    ProviderThrottled,
    backoff_delay,
    is_throttle,
)
from src.vector.topdown_summarizer import TopDownSummarizer
from test.bedrock_fakes import FakeBody, RejectingBedrockClient, anthropic_body


class _Service:
    def get_business_relevance_tier(self, *args):
        return None


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "slow down"}}, "InvokeModel")


class _ScriptedClient:
    """Raises ``throttles`` throttling errors, then returns a normal response."""

    def __init__(self, throttles: int, text: str = "ok"):
        self.throttles = throttles
        self.text = text
        self.calls = 0

    def invoke_model(self, **kwargs):
        import json

        self.calls += 1
        if self.calls <= self.throttles:
            raise _client_error("ThrottlingException")
        return {"body": FakeBody(json.dumps(anthropic_body(self.text)).encode("utf-8"))}


def _summarizer(*, retries: int = 5, threshold: int = 5):
    s = TopDownSummarizer("/tmp/project", "space", codekb_service=_Service())
    s._circuit_breaker = CircuitBreaker(threshold)
    s._throttle_max_retries = retries
    s.slept = []
    s._sleep = s.slept.append
    return s


@pytest.mark.parametrize("code", sorted(THROTTLE_ERROR_CODES))
def test_throttle_codes_are_recognised(code):
    assert is_throttle(_client_error(code))


def test_non_throttle_errors_are_not_throttles():
    assert not is_throttle(_client_error("ValidationException"))
    assert not is_throttle(RuntimeError("Rate exceeded"))
    assert not is_throttle(ValueError())


def test_throttled_call_is_retried_and_succeeds():
    s = _summarizer()
    client = s._bedrock_client = _ScriptedClient(throttles=2, text="hello")

    text, _stop = s._call_bedrock("p", "i")

    assert text == "hello"
    assert client.calls == 3


def test_absorbed_throttles_do_not_touch_the_breaker():
    s = _summarizer(threshold=5)
    for _ in range(10):
        s._bedrock_client = _ScriptedClient(throttles=2)
        s._call_bedrock("p", "i")

    assert not s._circuit_breaker.is_open
    assert s._should_stop() is None


def test_exhausted_retries_record_one_breaker_failure_and_raise():
    s = _summarizer(retries=2, threshold=2)
    client = s._bedrock_client = RejectingBedrockClient("Rate exceeded", code="ThrottlingException")

    with pytest.raises(ProviderThrottled):
        s._call_bedrock("p", "i")

    assert client.calls == 3
    assert not s._circuit_breaker.is_open  # one failure, threshold 2
    with pytest.raises(ProviderThrottled):
        s._call_bedrock("p", "i")
    assert s._circuit_breaker.is_open


def test_breaker_opens_after_threshold_exhausted_calls():
    s = _summarizer(retries=1, threshold=5)
    s._bedrock_client = RejectingBedrockClient("Rate exceeded", code="ThrottlingException")

    for _ in range(5):
        with pytest.raises(ProviderThrottled):
            s._call_bedrock("p", "i")

    assert s._should_stop() == "circuit_breaker_open"


def test_provider_throttled_is_a_runtime_error():
    assert issubclass(ProviderThrottled, RuntimeError)


def test_backoff_is_exponential_capped_and_jittered():
    rng = random.Random(7)
    ceilings = [min(10.0, 2.0 * 2**n) for n in range(6)]
    delays = [backoff_delay(n, 2.0, 10.0, rng) for n in range(6)]

    assert all(0.0 <= d <= c for d, c in zip(delays, ceilings))
    assert max(delays) <= 10.0
    assert len({round(d, 6) for d in delays}) > 1
    # the ceiling grows: over many draws the later attempts exceed the first ceiling
    assert max(backoff_delay(4, 2.0, 60.0, rng) for _ in range(50)) > 2.0
    assert backoff_delay(0, 0.0, 0.0) == 0.0


def test_sleeps_between_retries_use_the_backoff():
    s = _summarizer()
    s._bedrock_client = _ScriptedClient(throttles=3)

    s._call_bedrock("p", "i")

    assert len(s.slept) == 3
    assert all(0.0 <= d <= s._throttle_backoff_max_s for d in s.slept)


def test_no_retry_when_the_run_is_stopping():
    s = _summarizer()
    s._stop_reason = "token_budget_reached"
    client = s._bedrock_client = RejectingBedrockClient("x", code="ThrottlingException")

    with pytest.raises(ProviderThrottled):
        s._call_bedrock("p", "i")

    assert client.calls == 1
    assert s.slept == []


def test_non_throttle_error_is_not_retried_and_trips_the_breaker():
    s = _summarizer(threshold=1)
    client = s._bedrock_client = RejectingBedrockClient("boom", code="InternalServerException")

    with pytest.raises(RuntimeError):
        s._call_bedrock("p", "i")

    assert client.calls == 1
    assert s._circuit_breaker.is_open


def test_settings_error_still_wins_over_throttle():
    s = _summarizer(threshold=1)
    client = s._bedrock_client = RejectingBedrockClient(
        '"thinking.type.between_tools" is not supported for this model'
    )
    from src.core.llm_settings import LlmSettings, Workload

    s._llm = LlmSettings(
        Workload.SUMMARIZATION,
        model_id="eu.anthropic.claude-sonnet-5-5",
        max_tokens=8000,
        thinking="between_tools",
    )

    with pytest.raises(RuntimeError):
        s._call_bedrock("p", "i")

    assert client.calls == 1
    assert not s._circuit_breaker.is_open
    assert s._should_stop() == "invalid_llm_settings"
