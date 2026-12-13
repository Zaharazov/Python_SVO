import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from random import random
from typing import TypeVar

from .failures import FailureKind, classify_failure

T = TypeVar("T")

@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    initial_delay: float = 0.1
    max_delay: float = 5.0
    jitter: float = 0.05

    def __post_init__(self) -> None:
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts должен быть положительным целым числом")
        for value in (self.initial_delay, self.max_delay, self.jitter):
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Задержки должны быть конечными неотрицательными числами")
        if self.initial_delay > self.max_delay:
            raise ValueError("initial_delay не должен превышать max_delay")

    def delay_after(self, attempt_no: int, *, random_value: Callable[[], float] = random) -> float:
        if type(attempt_no) is not int or not 1 <= attempt_no < self.max_attempts:
            raise ValueError("Задержка допустима только перед следующей попыткой")
        delay = self.initial_delay
        remaining = attempt_no - 1
        if delay:
            while remaining and delay < self.max_delay:
                delay = min(self.max_delay, delay * 2)
                remaining -= 1
        if self.jitter and delay < self.max_delay:
            sample = random_value()
            if type(sample) not in (int, float) or not math.isfinite(sample) or not 0 <= sample <= 1:
                raise ValueError("Генератор jitter должен возвращать число от 0 до 1")
            delay = min(self.max_delay, delay + self.jitter * sample)
        return delay

async def retry_operation(
    operation: Callable[[], Awaitable[T]], policy: RetryPolicy, *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    random_value: Callable[[], float] = random,
    on_retry: Callable[[int, str], None] | None = None,
) -> T:
    previous_error = ""
    for attempt_no in range(1, policy.max_attempts + 1):
        if attempt_no > 1 and on_retry is not None:
            on_retry(attempt_no, previous_error)
        try:
            return await operation()
        except Exception as error:
            failure = classify_failure(error)
            if failure.kind != FailureKind.TRANSIENT or attempt_no == policy.max_attempts:
                raise
            previous_error = failure.code
        await sleep(policy.delay_after(attempt_no, random_value=random_value))
    raise RuntimeError("Исчерпаны попытки операции")