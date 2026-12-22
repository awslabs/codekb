"""The number of Bedrock calls in flight adapts to throttling."""

import json
import threading

import pytest
from botocore.exceptions import ClientError

from src.core import config as cfgmod
from src.core.circuit_breaker import CircuitBreaker
from src.vector.adaptive_concurrency import AdaptiveLimiter
from src.vector.topdown_summarizer import TopDownSummarizer
from test.bedrock_fakes import FakeBody, anthropic_body


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _limiter(initial=40, minimum=1, maximum=40, clock=None):
    return AdaptiveLimiter(initial, minimum, maximum, clock=clock or _Clock())


def test_rejects_inconsistent_bounds():
    with pytest.raises(ValueError):
        AdaptiveLimiter(initial=2, minimum=3, maximum=10)
    with pytest.raises(ValueError):
        AdaptiveLimiter(initial=11, minimum=1, maximum=10)
    with pytest.raises(ValueError):
        AdaptiveLimiter(initial=1, minimum=0, maximum=10)


def test_throttle_halves_the_limit():
    lim = _limiter()
    lim.on_throttle()
    assert lim.limit == 20


def test_limit_never_drops_below_minimum():
    clock = _Clock()
    lim = _limiter(initial=40, minimum=3, clock=clock)
    for _ in range(10):
        lim.on_throttle()
        clock.now += 10
    assert lim.limit == 3


def test_throttles_inside_the_cooldown_count_once():
    lim = _limiter()
    for _ in range(10):
        lim.on_throttle()
    assert lim.limit == 20


def test_throttle_after_the_cooldown_halves_again():
    clock = _Clock()
    lim = _limiter(clock=clock)
    lim.on_throttle()
    clock.now += 5.0
    lim.on_throttle()
    assert lim.limit == 10


def test_clean_streak_raises_the_limit_by_one():
    lim = _limiter(initial=4, maximum=10)
    for _ in range(3):
        lim.on_success()
    assert lim.limit == 4
    lim.on_success()
    assert lim.limit == 5


def test_limit_never_exceeds_maximum():
    lim = _limiter(initial=4, maximum=4)
    for _ in range(100):
        lim.on_success()
    assert lim.limit == 4


def test_success_after_a_retry_lowers_by_one_and_resets_the_streak():
    lim = _limiter(initial=20, maximum=40)
    for _ in range(15):
        lim.on_success()
    lim.on_success(retried=True)
    assert lim.limit == 19
    for _ in range(18):
        lim.on_success()
    assert lim.limit == 19  # the 15 earlier successes no longer count
    lim.on_success()
    assert lim.limit == 20


def test_a_throttle_resets_the_streak():
    clock = _Clock()
    lim = _limiter(initial=4, maximum=10, clock=clock)
    for _ in range(3):
        lim.on_success()
    lim.on_throttle()  # 4 -> 2, streak cleared
    assert lim.limit == 2
    lim.on_success()
    assert lim.limit == 2
    lim.on_success()
    assert lim.limit == 3


def test_slot_blocks_at_the_limit_and_wakes_on_release():
    lim = _limiter(initial=1, maximum=1)
    entered, release, second_in = threading.Event(), threading.Event(), threading.Event()

    def first():
        with lim.slot():
            entered.set()
            release.wait(5)

    def second():
        with lim.slot():
            second_in.set()

    t1 = threading.Thread(target=first)
    t1.start()
    assert entered.wait(5)
    t2 = threading.Thread(target=second)
    t2.start()
    assert not second_in.wait(0.2)
    release.set()
    assert second_in.wait(5)
    t1.join(5)
    t2.join(5)


def test_lowering_the_limit_does_not_cancel_running_calls():
    lim = _limiter(initial=4, maximum=4)
    release = threading.Event()
    inside = threading.Semaphore(0)
    finished = []

    def worker(i):
        with lim.slot():
            inside.release()
            release.wait(5)
            finished.append(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for _ in range(4):
        assert inside.acquire(timeout=5)
    lim.on_throttle()  # 4 -> 2 while 4 are running
    assert lim.limit == 2

    late_in = threading.Event()

    def late():
        with lim.slot():
            late_in.set()

    t = threading.Thread(target=late)
    t.start()
    assert not late_in.wait(0.2)  # 4 in flight, limit 2
    release.set()
    for th in threads + [t]:
        th.join(5)
    assert sorted(finished) == [0, 1, 2, 3]
    assert late_in.is_set()


def test_in_flight_calls_never_exceed_the_limit():
    lim = _limiter(initial=2, maximum=2)
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def worker():
        for _ in range(20):
            with lim.slot():
                with lock:
                    state["now"] += 1
                    state["peak"] = max(state["peak"], state["now"])
                threading.Event().wait(0.001)
                with lock:
                    state["now"] -= 1

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert state["peak"] == 2


# --- summarizer wiring -----------------------------------------------------


class _Service:
    def get_business_relevance_tier(self, *args):
        return None


class _Client:
    """Throttles ``throttles`` times, then succeeds ``retry_attempts`` SDK retries deep."""

    def __init__(self, throttles=0, retry_attempts=0):
        self.throttles = throttles
        self.retry_attempts = retry_attempts
        self.calls = 0

    def invoke_model(self, **kwargs):
        self.calls += 1
        if self.calls <= self.throttles:
            raise ClientError(
                {"Error": {"Code": "ThrottlingException", "Message": "slow"}}, "InvokeModel"
            )
        return {
            "body": FakeBody(json.dumps(anthropic_body("ok")).encode("utf-8")),
            "ResponseMetadata": {"RetryAttempts": self.retry_attempts},
        }


def _summarizer(client):
    s = TopDownSummarizer("/tmp/project", "space", codekb_service=_Service())
    s._circuit_breaker = CircuitBreaker(5)
    s._sleep = lambda _s: None
    s._bedrock_client = client
    return s


def test_summarizer_throttle_lowers_the_limit():
    s = _summarizer(_Client(throttles=1))
    ceiling = s._concurrency

    text, _stop = s._call_bedrock("p", "i")

    assert text == "ok"
    assert s._limiter is not None
    assert s._limiter.limit == max(1, ceiling // 2)


def test_summarizer_sdk_retry_lowers_the_limit_by_one():
    s = _summarizer(_Client(retry_attempts=2))
    s._call_bedrock("p", "i")
    assert s._limiter.limit == s._concurrency - 1


def test_adaptive_concurrency_false_keeps_a_fixed_limit(monkeypatch):
    real = cfgmod.require_config
    monkeypatch.setattr(
        cfgmod,
        "require_config",
        lambda key: False if key == "summarization.adaptive_concurrency" else real(key),
    )
    s = _summarizer(_Client(throttles=1))
    assert s._limiter is None
    text, _stop = s._call_bedrock("p", "i")
    assert text == "ok"


def test_unthrottled_run_stays_at_the_ceiling():
    s = _summarizer(_Client())
    for _ in range(200):
        s._call_bedrock("p", "i")
    assert s._limiter.limit == s._concurrency
