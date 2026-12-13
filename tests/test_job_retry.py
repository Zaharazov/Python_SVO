import random

import pytest

from school_lab.jobs.retry import RetryPolicy

def test_exponential_backoff_is_capped() -> None:
    policy = RetryPolicy(max_attempts=6, initial_delay=0.25, max_delay=1, jitter=0)
    assert [policy.delay_after(attempt) for attempt in range(1, 6)] == [0.25, 0.5, 1, 1, 1]

def test_jitter_uses_injected_generator_and_respects_cap() -> None:
    policy = RetryPolicy(max_attempts=4, initial_delay=1, max_delay=3, jitter=2)
    assert policy.delay_after(1, random_value=lambda: 0) == 1
    assert policy.delay_after(1, random_value=lambda: 0.25) == 1.5
    assert policy.delay_after(2, random_value=lambda: 1) == 3

def test_jitter_is_reproducible_with_a_fixed_generator() -> None:
    policy = RetryPolicy(max_attempts=5, initial_delay=0.1, max_delay=5, jitter=0.2)
    first, second = random.Random(42), random.Random(42)
    assert [policy.delay_after(i, random_value=first.random) for i in range(1, 5)] == [
        policy.delay_after(i, random_value=second.random) for i in range(1, 5)
    ]

def test_disabled_jitter_does_not_call_generator() -> None:
    def unexpected() -> float:
        raise AssertionError("randomness is disabled")

    assert RetryPolicy(jitter=0).delay_after(1, random_value=unexpected) == 0.1

def test_large_attempt_number_does_not_overflow() -> None:
    policy = RetryPolicy(max_attempts=100_001, initial_delay=0.1, max_delay=10, jitter=0)
    assert policy.delay_after(100_000) == 10

def test_zero_delay_is_allowed_without_waiting() -> None:
    policy = RetryPolicy(initial_delay=0, max_delay=0, jitter=0)
    assert policy.delay_after(1) == 0

@pytest.mark.parametrize("options", [
    {"max_attempts": 0}, {"max_attempts": -1}, {"max_attempts": True}, {"max_attempts": 1.5},
    {"initial_delay": -1}, {"initial_delay": float("nan")}, {"initial_delay": True},
    {"max_delay": -1}, {"max_delay": float("inf")},
    {"jitter": -0.1}, {"jitter": float("nan")}, {"jitter": True},
    {"initial_delay": 2, "max_delay": 1},
])
def test_invalid_retry_configuration_is_rejected(options: dict) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**options)

@pytest.mark.parametrize("attempt", [0, -1, 3, 4, True, 1.5])
def test_delay_requires_an_available_next_attempt(attempt) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=3).delay_after(attempt)

@pytest.mark.parametrize("sample", [-0.1, 1.1, float("nan"), float("inf"), True, "0.5"])
def test_invalid_random_samples_are_rejected(sample) -> None:
    with pytest.raises(ValueError):
        RetryPolicy().delay_after(1, random_value=lambda: sample)