from typing import Protocol

from ..hashing import stable_hash
from .comparison import ComparisonResult

def pair_comparison_key(left: str, right: str, config: dict[str, object]) -> str:
    return stable_hash({
        "left": stable_hash(left),
        "right": stable_hash(right),
        "config": stable_hash(config),
    })

class ComparisonCache(Protocol):
    def get(self, key: str) -> ComparisonResult | None: ...

    def set(self, key: str, result: ComparisonResult) -> None: ...

class InMemoryComparisonCache:
    def __init__(self) -> None:
        self._items: dict[str, ComparisonResult] = {}

    def get(self, key: str) -> ComparisonResult | None:
        return self._items.get(key)

    def set(self, key: str, result: ComparisonResult) -> None:
        self._items[key] = result